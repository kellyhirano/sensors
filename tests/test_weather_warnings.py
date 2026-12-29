"""Runs the real weather.pl with stub Perl modules and a fake curl; checks the published warnings."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / 'weather.pl'
STUBS = {
    'Weather.pm': 'package Weather; our $AUTOLOAD; sub new { bless {}, shift } sub AUTOLOAD { 1 } 1;',
    'JSON.pm': 'package JSON; use JSON::PP (); use parent "Exporter"; our @EXPORT = qw(to_json decode_json);'
               'sub new { JSON::PP->new }'
               'sub to_json { JSON::PP->new->canonical->encode($_[0]) } *decode_json = \\&JSON::PP::decode_json; 1;',
    'DBI.pm': 'package DBI; 1;',
    'Net/MQTT/Simple.pm': 'package Net::MQTT::Simple; sub new { bless {}, shift } sub disconnect {}'
                          'sub retain { print "$_[1]\\t$_[2]\\n" } 1;',
}
pytestmark = pytest.mark.skipif(not shutil.which('perl'), reason='needs perl')


def run(tmp_path, reply, *args):
    """reply: alerts JSON text, or None for a failed request. Forecast requests always fail.
    Returns the published warnings list, or None if nothing was published."""
    for name, body in STUBS.items():
        f = tmp_path / 'lib' / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    # weather.pl puts /home/pi/sign first; drop that so a Pi's real module can't be used
    (tmp_path / 'weather.pl').write_text(re.sub(r"(?m)^use lib .*$", '', SCRIPT.read_text()))
    (tmp_path / 'sensor.conf').write_text('[ALL]\nmqtt_host = none.invalid\n')
    (tmp_path / 'reply').write_text(reply or '')
    curl = tmp_path / 'bin' / 'curl'
    curl.parent.mkdir(exist_ok=True)
    curl.write_text('#!/bin/sh\ncase "$*" in *alerts/active*) %s;; *) exit 22;; esac\n'
                    % ('exit 22' if reply is None else 'cat "%s/reply"' % tmp_path))
    curl.chmod(0o755)
    env = {**os.environ, 'PERL5LIB': str(tmp_path / 'lib'), 'PATH': '%s:%s' % (curl.parent, os.environ['PATH']),
           'TZ': 'America/Los_Angeles'}
    r = subprocess.run(['perl', 'weather.pl', *(args or ('--exclude-forecast', '--silent'))],
                       cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert 'weewx/sensor\t' in r.stdout, r.stderr
    run.topics = dict(l.split('\t', 1) for l in r.stdout.splitlines() if '\t' in l)
    got = [l.split('\t', 1)[1] for l in r.stdout.splitlines() if l.startswith('weathergov/warnings\t')]
    assert len(got) <= 1
    return json.loads(got[0]) if got else None


def alerts(*props):
    return json.dumps({'features': [{'properties': {'event': 'Flood Watch', **p}} for p in props]})


T = {k: '2030-01-0%dT04:00:00-08:00' % i for i, k in enumerate(('onset', 'effective', 'ends', 'expires'), 1)}


def test_times_and_unchanged_text(tmp_path):
    w = run(tmp_path, alerts({**T, 'status': 'Actual', 'messageType': 'Update'}))
    assert w == [{'title': 'FLOOD WATCH', 'desc': w[0]['desc'], 'start': T['onset'], 'end': T['ends']}]
    assert re.fullmatch(r'thru (Thu )?4a', w[0]['desc'])   # the weekday is dropped when it is today


def test_fallbacks_and_missing_times(tmp_path):
    a, b = run(tmp_path, alerts({**T, 'onset': None, 'ends': None}, {}))
    assert (a['start'], a['end']) == (T['effective'], T['expires'])
    assert b == {'title': 'FLOOD WATCH', 'desc': '', 'start': None, 'end': None}


def test_drops_test_and_cancelled_alerts(tmp_path):
    assert run(tmp_path, alerts({'status': 'Test'}, {'status': 'Actual', 'messageType': 'Cancel'})) == []


@pytest.mark.parametrize('reply', [None, 'not json', '{}', '{"features": null}', '[]'])
def test_failure_keeps_the_last_list(tmp_path, reply):
    assert run(tmp_path, reply) is None


def test_no_alerts_publishes_empty_list(tmp_path):
    assert run(tmp_path, '{"features": []}') == []


def test_hourly_run_publishes_even_if_the_forecast_fails(tmp_path):
    assert len(run(tmp_path, alerts(T), '--silent')) == 1


def test_nws_feed_has_filtered_alerts_and_check_time(tmp_path):
    run(tmp_path, alerts({**T, 'headline': 'Flood \u00e9', 'description': 'long'}, {'messageType': 'Cancel'}))
    feed = json.loads(run.topics['weathergov/nws/alerts'])
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', feed['checked_at'])
    assert [(a['event'], a['onset'], a['headline']) for a in feed['items']] == [('Flood Watch', T['onset'], 'Flood \u00e9')]
    assert 'description' not in feed['items'][0]
    config = json.loads(run.topics['homeassistant/sensor/weather_warnings_checked/config'])
    assert config['state_topic'] == 'weathergov/nws/alerts' and config['device_class'] == 'timestamp'
    assert config['json_attributes_topic'] == 'weathergov/nws/alerts'
    run(tmp_path, None)
    assert 'weathergov/nws/alerts' not in run.topics
