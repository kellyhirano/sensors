#!/usr/bin/env python3

import xml.etree.ElementTree as ET
import configparser
import http.client
import fcntl, sys
import json
import re
import time
import base64
import sqlite3
import paho.mqtt.publish as publish
import logging
import logging.handlers
import urllib.parse
import urllib.request

# Only one proess allowed to be running
lock_file = '/tmp/rainforest.exists'
fp = open(lock_file, 'w')
try:
  fcntl.lockf(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
except IOError:
  print ('Only one instance may run. Delete lockfile ' + lock_file)
  sys.exit(0)


def save_data_to_db(db_file, load):
  """
  Connect to the specified sqlite3 db_file and save the load value to the rainforest table.
  """

  # Connect to the db, get a cursor
  connection = sqlite3.connect(db_file, timeout=30)
  cursor = connection.cursor()

  # Collect the data of tuples into an array
  data_to_db = ( load, )

  # Execute these statements en masse against the list
  cursor.execute('replace into rainforest (load) values (?)', data_to_db)

  # Don't forget to commit!
  connection.commit()
  connection.close()


def publish_to_mqtt(mqtt_host, payload, channel):
  """
  Publish the payload to the specified mqtt server and channel.
  """
  try:
    publish.single( 'rainforest/' + channel, payload, hostname=mqtt_host, retain=True )

  except Exception as ex:
    logging.warning('Publishing to mqtt error')
    logging.warning('Type: ' + str(type(ex)))

def format_load_string(raw_load):
  """
  Clean up the raw load number to be of the format 0.3f
  """

  try:
    #formatted_load = re.sub(r'[^0-9.]', r'', raw_load)
    formatted_load = '{:0.3f}'.format(float(raw_load.strip()))

    return formatted_load

  except Exception as ex:
    logging.warning('Load string formatting error')
    logging.warning('Type: ' + str(type(ex)))
    logging.warning('raw_load: ' + str(raw_load))


def get_hourly_average(db_file):
  """Calculate average load over the last 60 minutes.

  The datetime column is UTC (CURRENT_TIMESTAMP), so compare against UTC now.
  """
  try:
    connection = sqlite3.connect(db_file, timeout=30)
    cursor = connection.cursor()
    cursor.execute("""
      SELECT AVG(load), COUNT(*)
      FROM rainforest
      WHERE datetime >= datetime('now', '-60 minutes')
    """)
    row = cursor.fetchone()
    connection.close()

    if row and row[0] is not None:
      return {
        'avg_kw': round(row[0], 3),
        'sample_count': row[1]
      }
  except Exception as ex:
    logging.warning('Error getting hourly average: ' + str(ex))
  return None


def get_24h_comparison(db_file):
  """Compare current hour average to same hour 24h ago."""
  try:
    connection = sqlite3.connect(db_file, timeout=30)
    cursor = connection.cursor()

    # Current hour average (last 60 min)
    cursor.execute("""
      SELECT AVG(load)
      FROM rainforest
      WHERE datetime >= datetime('now', '-60 minutes')
    """)
    current_avg = cursor.fetchone()[0]

    # 24h ago average (2-hour window centered on 24h ago)
    cursor.execute("""
      SELECT AVG(load)
      FROM rainforest
      WHERE datetime >= datetime('now', '-25 hours')
        AND datetime < datetime('now', '-23 hours')
    """)
    past_avg = cursor.fetchone()[0]
    connection.close()

    if current_avg is not None and past_avg is not None and past_avg > 0:
      diff = current_avg - past_avg
      return {
        'current_hour_avg': round(current_avg, 3),
        'hour_24h_ago_avg': round(past_avg, 3),
        'diff_kw': round(diff, 3)
      }
  except Exception as ex:
    logging.warning('Error getting 24h comparison: ' + str(ex))
  return None


def get_daily_total(db_file):
  """Calculate total kWh consumed today (since midnight)."""
  try:
    connection = sqlite3.connect(db_file, timeout=30)
    cursor = connection.cursor()
    # Each sample represents ~1 minute of usage
    # kWh = kW * hours, so each minute sample = kW * (1/60) hours
    cursor.execute("""
      SELECT SUM(load) / 60.0
      FROM rainforest
      WHERE date(datetime, 'localtime') = date('now', 'localtime')
    """)
    row = cursor.fetchone()
    connection.close()

    if row and row[0] is not None:
      return {'total_kwh': round(row[0], 2)}
  except Exception as ex:
    logging.warning('Error getting daily total: ' + str(ex))
  return None


def get_peak_today(db_file):
  """Get highest instantaneous demand today."""
  try:
    connection = sqlite3.connect(db_file, timeout=30)
    cursor = connection.cursor()
    cursor.execute("""
      SELECT MAX(load), datetime(datetime, 'localtime')
      FROM rainforest
      WHERE date(datetime, 'localtime') = date('now', 'localtime')
    """)
    row = cursor.fetchone()
    connection.close()

    if row and row[0] is not None:
      peak_time = "??:??"
      if row[1]:
        try:
          peak_time = row[1][11:16]  # "YYYY-MM-DD HH:MM:SS" -> "HH:MM"
        except:
          pass
      return {
        'peak_kw': round(row[0], 3),
        'peak_time': peak_time
      }
  except Exception as ex:
    logging.warning('Error getting peak today: ' + str(ex))
  return None


def publish_aggregate_metrics(db_file, mqtt_host):
  """Calculate and publish all aggregate metrics."""
  try:
    hourly = get_hourly_average(db_file)
    if hourly:
      publish_to_mqtt(mqtt_host, json.dumps(hourly), 'hourly')

    compare = get_24h_comparison(db_file)
    if compare:
      publish_to_mqtt(mqtt_host, json.dumps(compare), '24h_compare')

    daily = get_daily_total(db_file)
    if daily:
      publish_to_mqtt(mqtt_host, json.dumps(daily), 'daily')

    peak = get_peak_today(db_file)
    if peak:
      publish_to_mqtt(mqtt_host, json.dumps(peak), 'peak')

  except Exception as ex:
    logging.warning('Error publishing aggregate metrics: ' + str(ex))


def create_request_body(config, logging):
  """
  Merely return the XML command (given a hardware_address) to be POSTed to the Rainforest
  """

  request_body = '''<Command>
 <Name>device_query</Name>
 <DeviceDetails>
 <HardwareAddress>{hardware}</HardwareAddress>
 </DeviceDetails>
 <Components>
 <Component>
 <Name>Main</Name>
 <Variables>
 <Variable>
 <Name>zigbee:InstantaneousDemand</Name>
 </Variable>
 </Variables>
 </Component>
 </Components>
</Command>'''.format(hardware = config.get('RAINFOREST', 'hardware_address'))

  logging.info('Request Body: ' + request_body)

  return request_body


def create_request_headers(config, logging):
  """
  Create the request header, including the authorization header
  """

  username = config.get('RAINFOREST', 'username')
  password = config.get('RAINFOREST', 'password')
  user_pass = username + ':' + password
  user_pass_ascii = base64.b64encode(user_pass.encode('ascii'))
  basic_cred = "Basic " + user_pass_ascii.decode('UTF-8')

  request_headers = {"Content-type": "application/x-www-form-urlencoded", "Authorization": basic_cred}

  logging.info('Request Headers: ' + str(request_headers))

  return request_headers


def extract_load_from_xml(raw_xml):
  """
  Take in raw XML, parse it, extract the InstantaneousDemand load from the XML
  """

  logging.info("In extract_load_from_xml")

  try:
    xml_root = ET.fromstring(raw_xml)
    for variable in xml_root.findall("./Components/Component/Variables/Variable"):
      if ( variable[0].text == 'zigbee:InstantaneousDemand' ):
        raw_load = variable[1].text 
        logging.info('raw_load: ' + str(raw_load))

        if ( raw_load is not None ):
          formatted_load = format_load_string(raw_load)
          logging.info('formatted_load: ' + str(formatted_load))
          return formatted_load

  except (ET.ParseError):
    logging.warning('Failed to parse XML from Rainforest')
    logging.warning(raw_xml)

  ## Will return 'None" on error/no match


def extract_connection_status(raw_xml):
  """
  Return the meter's DeviceDetails/ConnectionStatus (e.g. 'Connected', 'Not joined'),
  or None if the response has no such element or cannot be parsed.
  While the meter is not joined, the EAGLE keeps returning its last demand reading.
  """

  try:
    return ET.fromstring(raw_xml).findtext("./DeviceDetails/ConnectionStatus")
  except ET.ParseError:
    return None


def heartbeat_with_status(heartbeat_url, status, msg):
  """
  Return the Uptime Kuma push URL with its query replaced by status and msg.
  """

  parts = urllib.parse.urlsplit(heartbeat_url)
  query = urllib.parse.urlencode({'status': status, 'msg': msg})
  return urllib.parse.urlunsplit(parts._replace(query=query))


def disconnected_heartbeat(heartbeat_url, meter_status, seconds_since_reading):
  """
  Heartbeat URL to push while the meter is not connected. The link can drop for ~30 s many
  times an hour and recover, so only report down after 5 minutes without a live reading
  (seconds_since_reading is None if there has been none since startup).
  """

  if seconds_since_reading is not None and seconds_since_reading < 300:
    return heartbeat_url
  return heartbeat_with_status(
      heartbeat_url, 'down', 'EAGLE meter ' + meter_status + '; readings frozen')


def push_heartbeat(url):
  try:
    urllib.request.urlopen(url, timeout=5).close()
  except Exception:
    pass


# Gather our code in a main() function
def main():
    """
    Read in config file, set up logging, run main loop
    """

    config = configparser.ConfigParser()
    config.read('sensor.conf')

    log_file = config.get('ALL', 'base_dir') + '/rainforest.log'
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=1024*1024, backupCount=3)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.WARN)
    # paho 2.x logs "Client is not connected" at ERROR on every clean publish.single()
    # disconnect. Real publish failures raise and are logged by publish_to_mqtt().
    logging.getLogger('paho.mqtt.client').setLevel(logging.CRITICAL)

    request_body = create_request_body(config, logging)
    request_headers = create_request_headers(config, logging)

    last_save_minute = -1
    last_aggregate_minute = -1
    last_reading = None
    while_loop_sleep = 3
    mqtt_host = config.get('ALL', 'mqtt_host')
    db_file = config.get('ALL', 'db_file')
    try:
        heartbeat_url = config.get('RAINFOREST', 'heartbeat_url')
    except configparser.NoOptionError:
        heartbeat_url = None

    while True:

      ## Make the connection and get the XML response
      response = None
      xml_response = None
      connection = None

      try:
        logging.info("Start while loop")

        connection = http.client.HTTPConnection(config.get('RAINFOREST', 'eagle_ip'), timeout=10)
        connection.set_debuglevel(0)
        connection.request("POST", "/cgi-bin/post_manager", request_body, request_headers);

        response = connection.getresponse()
        xml_response = response.read()

        logging.info('Status: ' + str(response.status))
        logging.info('Reason: ' + response.reason)
        logging.info('Headers: ' + str(response.getheaders()))
        logging.info('Response: ' + xml_response.decode('UTF-8'))

      except Exception as ex:
        logging.warning('Connection error: ' + str(type(ex).__name__) + ' - ' + str(ex))
        if response is not None:
          logging.warning('Status: ' + str(response.status))
          logging.warning('Reason: ' + response.reason)
        if xml_response is not None:
          logging.warning('Response: ' + xml_response.decode('UTF-8'))

        if connection is not None:
          try:
            connection.close()
          except:
            pass
        time.sleep(while_loop_sleep * 2)
        continue

      ## A meter that is not joined still returns its last reading: don't record it
      meter_status = extract_connection_status(xml_response)
      if meter_status is not None and meter_status != 'Connected':
        curr_time = time.localtime()
        if curr_time[4] % 5 == 0 and curr_time[4] != last_aggregate_minute:
          last_aggregate_minute = curr_time[4]
          logging.warning('EAGLE meter ConnectionStatus: ' + meter_status)
          if heartbeat_url:
            since = None if last_reading is None else time.monotonic() - last_reading
            push_heartbeat(disconnected_heartbeat(heartbeat_url, meter_status, since))
        connection.close()
        time.sleep(while_loop_sleep)
        continue

      ## Parse the XML
      formatted_load = extract_load_from_xml(xml_response)

      if ( formatted_load is not None  ):
        last_reading = time.monotonic()
        publish_to_mqtt(mqtt_host, '{"instantaneous": ' + formatted_load + '}', 'load')

        ## Don't save to the db more than once a minute
        curr_time = time.localtime()
        if ( curr_time[4] != last_save_minute ):
          last_save_minute = curr_time[4]
          save_data_to_db(db_file, formatted_load)

        ## Publish aggregate metrics every 5 minutes
        if curr_time[4] % 5 == 0 and curr_time[4] != last_aggregate_minute:
          last_aggregate_minute = curr_time[4]
          publish_aggregate_metrics(db_file, mqtt_host)
          if heartbeat_url:
            push_heartbeat(heartbeat_url)

      connection.close()
      time.sleep(while_loop_sleep)

# Standard boilerplate to call the main() function to begin
# the program.
if __name__ == '__main__':
    main()

'''
<Device>
  <DeviceDetails>
    <Name>Power Meter</Name>
    <HardwareAddress>redacted</HardwareAddress>
    <NetworkInterface>redacted</NetworkInterface>
    <Protocol>Zigbee</Protocol>
    <NetworkAddress>redacted</NetworkAddress>
    <Manufacturer>Generic</Manufacturer>
    <ModelId>electric_meter</ModelId>
    <LastContact>redacted</LastContact>
    <ConnectionStatus>Connected</ConnectionStatus>
  </DeviceDetails>
  <Components>
    <Component>
      <HardwareId></HardwareId>
      <FixedId>0</FixedId>
      <Name>Main</Name>
      <Variables>
        <Variable>
          <Name>zigbee:InstantaneousDemand</Name>
          <Value>2.151000 kW</Value>
          <Units>kW</Units>
        </Variable>
      </Variables>
    </Component>
  </Components>
</Device>

<Command>
 <Name>device_query</Name>
 <DeviceDetails>
 <HardwareAddress>redacted</HardwareAddress>
 </DeviceDetails>
 <Components>
 <Component>
 <Name>Main</Name>
 <Variables>
 <Variable>
 <Name>zigbee:InstantaneousDemand</Name>
 </Variable>
 </Variables>
 </Component>
 </Components>
</Command>
'''
