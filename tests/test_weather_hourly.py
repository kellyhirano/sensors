"""Runs the real weather.pl (stubs from test_weather_warnings) and checks weathergov/hourly."""

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from test_weather_warnings import SCRIPT, STUBS, pytestmark  # noqa: F401

PST = timezone(timedelta(hours=-8))
WEEK = {'properties': {'periods': [{'name': 'Today', 'temperature': 58, 'shortForecast': 'Rain'}]}}


def hour(offset, **extra):
    start = datetime.now(PST).replace(minute=0, second=0, microsecond=0) + timedelta(hours=offset)
    return {'startTime': start.isoformat(), 'temperature': 56, 'windSpeed': '10 to 15 mph', 'windDirection': 'SSE',
            'probabilityOfPrecipitation': {'value': 90}, 'shortForecast': 'Light Rain', 'isDaytime': True, 'icon': 'x', **extra}


def run(tmp_path, hourly, week=WEEK, *args):
    """hourly: periods, raw reply text, or None for a failed request. Returns (hourly payload text or None, topics)."""
    for name, body in STUBS.items():
        f = tmp_path / 'lib' / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    # stop after the forecast is published: the temptrend needs the NCEI caches and the weewx database
    script = re.sub(r"(?m)^use lib .*$", '', SCRIPT.read_text()).replace('my $temptrend = build', 'exit 0; my $temptrend = build')
    (tmp_path / 'weather.pl').write_text(script)
    (tmp_path / 'sensor.conf').write_text('[ALL]\nmqtt_host = none.invalid\n')
    for name, reply in (('hourly', {'properties': {'periods': hourly}} if isinstance(hourly, list) else hourly), ('week', week)):
        if reply is not None:
            (tmp_path / name).write_text(reply if isinstance(reply, str) else json.dumps(reply))
    curl = tmp_path / 'bin' / 'curl'
    curl.parent.mkdir()
    curl.write_text('#!/bin/sh\necho "$*" >> asked\ncase "$*" in *forecast/hourly*) f=hourly;; *forecast*) f=week;; *) exit 22;; esac\n'
                    '[ -f $f ] || exit 22\ncat $f\n')
    curl.chmod(0o755)
    env = {**os.environ, 'PERL5LIB': str(tmp_path / 'lib'), 'PATH': '%s:%s' % (curl.parent, os.environ['PATH']),
           'TZ': 'America/Los_Angeles'}
    r = subprocess.run(['perl', 'weather.pl', '--silent', *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    topics = dict(l.split('\t', 1) for l in r.stdout.splitlines() if '\t' in l)
    return topics.get('weathergov/hourly'), topics


def test_36_hours_from_the_current_one(tmp_path):
    text, _ = run(tmp_path, [hour(i) for i in range(-2, 60)])
    got = json.loads(text)
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', got['checked_at'])
    assert [h['start'] for h in got['hours']] == [hour(i)['startTime'] for i in range(36)]
    assert got['hours'][0] == {'start': hour(0)['startTime'], 'temp': 56, 'precip_chance': 90, 'wind': 15,
                               'wind_dir': 'SSE', 'forecast': 'Light Rain', 'daytime': True}


def test_missing_values_are_null(tmp_path):
    text, _ = run(tmp_path, [hour(0, probabilityOfPrecipitation={'value': None}, windSpeed=None), hour(1, windSpeed='9 mph')])
    a, b = json.loads(text)['hours']
    assert (a['precip_chance'], a['wind'], b['wind']) == (None, None, 9)


def test_never_over_7_kb(tmp_path):
    text, _ = run(tmp_path, [hour(i, shortForecast='x' * 200) for i in range(40)])
    assert len(text) < 7000 and json.loads(text)['hours'][0]['start'] == hour(0)['startTime']


@pytest.mark.parametrize('reply', [None, 'not json', '{}', '[]', [], [{'startTime': None}], [hour(-3)]])
def test_failure_keeps_the_last_hours_and_still_publishes_the_forecast(tmp_path, reply):
    text, topics = run(tmp_path, reply)
    assert text is None and 'weathergov/forecast' in topics


def test_hourly_is_published_even_if_the_forecast_fails(tmp_path):
    text, topics = run(tmp_path, [hour(0)], None)
    assert text and 'weathergov/forecast' not in topics


def test_five_minute_run_does_not_fetch_it(tmp_path):
    assert run(tmp_path, [hour(0)], WEEK, '--exclude-forecast')[0] is None
    assert 'hourly' not in (tmp_path / 'asked').read_text()
