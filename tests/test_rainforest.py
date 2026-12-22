import base64
import logging
import os
import sqlite3
import time

import pytest

from rainforest_loop import (
    format_load_string,
    create_request_body,
    create_request_headers,
    extract_load_from_xml,
    extract_connection_status,
    disconnected_heartbeat,
    heartbeat_with_status,
    get_hourly_average,
    get_24h_comparison,
    get_peak_today,
)


class MockConfig:
    """Minimal stand-in for configparser.ConfigParser."""
    def __init__(self, data):
        self._data = data

    def get(self, section, key):
        return self._data[key]


# --- format_load_string ---

class TestFormatLoadString:
    def test_plain_number(self):
        assert format_load_string("2.151") == "2.151"

    def test_strips_whitespace(self):
        assert format_load_string("  2.151  ") == "2.151"

    def test_integer_input(self):
        assert format_load_string("3") == "3.000"

    def test_zero(self):
        assert format_load_string("0") == "0.000"

    def test_invalid_string_returns_none(self):
        assert format_load_string("not_a_number") is None

    def test_none_input_returns_none(self):
        assert format_load_string(None) is None


# --- extract_load_from_xml ---

VALID_XML = b"""<Device>
  <Components>
    <Component>
      <Name>Main</Name>
      <Variables>
        <Variable>
          <Name>zigbee:InstantaneousDemand</Name>
          <Value>2.151</Value>
          <Units>kW</Units>
        </Variable>
      </Variables>
    </Component>
  </Components>
</Device>"""

WRONG_VARIABLE_XML = b"""<Device>
  <Components>
    <Component>
      <Name>Main</Name>
      <Variables>
        <Variable>
          <Name>zigbee:SomethingElse</Name>
          <Value>2.151</Value>
          <Units>kW</Units>
        </Variable>
      </Variables>
    </Component>
  </Components>
</Device>"""


class TestExtractLoadFromXml:
    def test_valid_xml_returns_load(self):
        result = extract_load_from_xml(VALID_XML)
        assert result == "2.151"

    def test_wrong_variable_name_returns_none(self):
        assert extract_load_from_xml(WRONG_VARIABLE_XML) is None

    def test_invalid_xml_returns_none(self):
        assert extract_load_from_xml(b"this is not xml") is None

    def test_empty_bytes_returns_none(self):
        assert extract_load_from_xml(b"") is None


# --- extract_connection_status / heartbeat_with_status ---

def _device_xml(status):
    return ("<Device><DeviceDetails><Name>Power Meter</Name>"
            "<ConnectionStatus>%s</ConnectionStatus></DeviceDetails>"
            "<Components/></Device>" % status).encode()


class TestConnectionStatus:
    def test_connected(self):
        assert extract_connection_status(_device_xml("Connected")) == "Connected"

    def test_not_joined(self):
        assert extract_connection_status(_device_xml("Not joined")) == "Not joined"

    def test_missing_element_returns_none(self):
        assert extract_connection_status(b"<Device><Components/></Device>") is None

    def test_invalid_xml_returns_none(self):
        assert extract_connection_status(b"not xml") is None


class TestHeartbeatWithStatus:
    def test_replaces_existing_query(self):
        url = heartbeat_with_status(
            "http://kuma:3001/api/push/abc?status=up&msg=OK&ping=", "down", "EAGLE meter Not joined")
        assert url == "http://kuma:3001/api/push/abc?status=down&msg=EAGLE+meter+Not+joined"

    def test_adds_query(self):
        url = heartbeat_with_status("http://kuma:3001/api/push/abc", "down", "x")
        assert url == "http://kuma:3001/api/push/abc?status=down&msg=x"


class TestDisconnectedHeartbeat:
    URL = "http://kuma:3001/api/push/abc?status=up&msg=OK"

    def test_brief_drop_stays_up(self):
        assert disconnected_heartbeat(self.URL, "Disconnected", 30) == self.URL

    @pytest.mark.parametrize("since", [300, 3600, None])
    def test_sustained_or_unknown_is_down(self, since):
        assert "status=down" in disconnected_heartbeat(self.URL, "Not joined", since)


# --- create_request_body ---

class TestCreateRequestBody:
    def test_contains_hardware_address(self):
        config = MockConfig({'hardware_address': '0xABCD1234'})
        body = create_request_body(config, logging)
        assert '<HardwareAddress>0xABCD1234</HardwareAddress>' in body

    def test_contains_demand_variable(self):
        config = MockConfig({'hardware_address': '0xABCD1234'})
        body = create_request_body(config, logging)
        assert 'zigbee:InstantaneousDemand' in body

    def test_contains_device_query_command(self):
        config = MockConfig({'hardware_address': '0xABCD1234'})
        body = create_request_body(config, logging)
        assert '<Name>device_query</Name>' in body


# --- create_request_headers ---

class TestCreateRequestHeaders:
    def test_authorization_header_correct(self):
        config = MockConfig({'username': 'testuser', 'password': 'testpass'})
        headers = create_request_headers(config, logging)
        expected_b64 = base64.b64encode(b'testuser:testpass').decode('UTF-8')
        assert headers['Authorization'] == f'Basic {expected_b64}'

    def test_content_type_header(self):
        config = MockConfig({'username': 'testuser', 'password': 'testpass'})
        headers = create_request_headers(config, logging)
        assert headers['Content-type'] == 'application/x-www-form-urlencoded'

    def test_special_chars_in_credentials(self):
        config = MockConfig({'username': 'user@host', 'password': 'p@ss:w0rd'})
        headers = create_request_headers(config, logging)
        expected_b64 = base64.b64encode(b'user@host:p@ss:w0rd').decode('UTF-8')
        assert headers['Authorization'] == f'Basic {expected_b64}'


# --- SQLite aggregates (datetime column is UTC via CURRENT_TIMESTAMP) ---

@pytest.fixture
def db_file(tmp_path):
    path = str(tmp_path / 'sensors.db')
    with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'rainforest.sql')) as f:
        schema = f.read()
    conn = sqlite3.connect(path)
    conn.executescript(schema)
    # One sample per minute: 1.0 kW for the last hour, 9.0 kW 2-8h ago,
    # 2.0 kW around 24h ago.
    rows = [(f'-{m} minutes', 1.0) for m in range(0, 60)]
    rows += [(f'-{m} minutes', 9.0) for m in range(120, 480)]
    rows += [(f'-{m} minutes', 2.0) for m in range(23 * 60 + 5, 25 * 60 - 5)]
    for offset, load in rows:
        conn.execute("insert into rainforest (datetime, load) values (datetime('now', ?), ?)", (offset, load))
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def pacific_tz():
    old = os.environ.get('TZ')
    os.environ['TZ'] = 'America/Los_Angeles'
    time.tzset()
    yield
    if old is None:
        del os.environ['TZ']
    else:
        os.environ['TZ'] = old
    time.tzset()


class TestAggregatesUseUtc:
    def test_hourly_average_covers_only_last_hour(self, db_file, pacific_tz):
        result = get_hourly_average(db_file)
        assert result == {'avg_kw': 1.0, 'sample_count': 60}

    def test_24h_comparison_window(self, db_file, pacific_tz):
        result = get_24h_comparison(db_file)
        assert result == {'current_hour_avg': 1.0, 'hour_24h_ago_avg': 2.0, 'diff_kw': -1.0}

    def test_peak_time_is_local(self, db_file, pacific_tz):
        conn = sqlite3.connect(db_file)
        conn.execute("insert into rainforest (datetime, load) values (datetime('now', '-1 second'), 50.0)")
        local_hhmm = conn.execute("select strftime('%H:%M', 'now', '-1 second', 'localtime')").fetchone()[0]
        conn.commit()
        conn.close()
        result = get_peak_today(db_file)
        assert result['peak_kw'] == 50.0
        assert result['peak_time'] == local_hhmm
