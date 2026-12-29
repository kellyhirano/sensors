"""Runs the sign's real Weather.pm with a stub MQTT feed and a fake curl: feed first, NWS only as backup."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parent.parent / 'sign' / 'Weather.pm'
STUBS = {
    'DBI.pm': 'package DBI; sub connect { undef } 1;',
    'Time/ParseDate.pm': 'package Time::ParseDate; use parent "Exporter"; our @EXPORT = qw(parsedate); sub parsedate { undef } 1;',
    'Net/MQTT/Simple.pm': 'package Net::MQTT::Simple; sub new { bless {}, shift } sub disconnect {}'
                          'sub get { die "refused\\n" if $ENV{FEED_DOWN}; map { my ($k) = m{([^/]+)$};'
                          'my $r; if (open my $f, "<", "feed.$k") { local $/; $r = <$f> } $r } @{$_[1]} } 1;',
}
MAIN = ('use lib "lib"; use Weather; my $w = bless {}, "Weather"; $w->updateForecast();'
        'print JSON::PP->new->ascii->encode({text => $w->getARForecastText, warn => $w->getWarningText});')
pytestmark = pytest.mark.skipif(not shutil.which('perl'), reason='needs perl')


def period(text):
    return {'name': 'Today', 'temperature': 58, 'isDaytime': True, 'shortForecast': 'Rain', 'detailedForecast': text,
            'probabilityOfPrecipitation': {'value': 98}}


def alert(event, **extra):
    return {'event': event, 'status': 'Actual', 'onset': '2020-01-01T00:00:00Z', 'ends': '2099-01-02T00:00:00Z', **extra}


def run(tmp_path, alerts_age=60, forecast_age=60, nws_up=True, feed_down=False, raw=None):
    """Returns (forecast texts, warnings, URLs asked for). An age of None means the topic is missing."""
    for name, body in {**STUBS, 'Weather.pm': MODULE.read_text().replace('/home/pi/sensors/', '')}.items():
        f = tmp_path / 'lib' / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    (tmp_path / 'sensor.conf').write_text('[ALL]\nmqtt_host = none.invalid\n')
    for kind, age, items in (('alerts', alerts_age, [alert('Feed Watch')]), ('forecast', forecast_age, [period('From feed.')])):
        if age is not None:
            at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - age))
            (tmp_path / ('feed.' + kind)).write_text(raw or json.dumps({'checked_at': at, 'items': items}))
    (tmp_path / 'nws.alerts').write_text(json.dumps({'features': [
        {'properties': alert('Direct Watch')}, {'properties': alert('Old', messageType='Cancel')}]}))
    (tmp_path / 'nws.forecast').write_text(json.dumps({'properties': {'periods': [period('From NWS.')]}}))
    curl = tmp_path / 'bin' / 'curl'
    curl.parent.mkdir()
    curl.write_text('#!/bin/sh\ncase "$*" in *alerts*) k=alerts;; *) k=forecast;; esac\necho $k >> asked\n'
                    + ('cat nws.$k\n' if nws_up else 'exit 22\n'))
    curl.chmod(0o755)
    env = {**os.environ, 'PATH': '%s:%s' % (curl.parent, os.environ['PATH']), 'TZ': 'America/Los_Angeles',
           **({'FEED_DOWN': '1'} if feed_down else {})}
    r = subprocess.run(['perl', '-e', MAIN], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out, asked = json.loads(r.stdout), tmp_path / 'asked'
    return ' '.join(out['text']), ' '.join(out['warn']), sorted(asked.read_text().split()) if asked.exists() else []


def test_fresh_feed_never_asks_nws(tmp_path):
    text, warn, asked = run(tmp_path, 29 * 60, 119 * 60)
    assert 'From feed' in text and 'FEED WATCH' in warn and asked == []


def test_only_the_old_topic_falls_back(tmp_path):
    text, warn, asked = run(tmp_path, 31 * 60, 60 * 60)
    assert 'From feed' in text and 'DIRECT WATCH' in warn and 'OLD' not in warn and asked == ['alerts']


@pytest.mark.parametrize('kw', [dict(alerts_age=None, forecast_age=None), dict(feed_down=True),
                                dict(raw='not json'), dict(raw='{"checked_at": "2026-13-01T10:00:00Z", "items": []}'), dict(raw='[]'), dict(raw='{"items": []}')])
def test_missing_or_broken_feed_falls_back(tmp_path, kw):
    text, warn, asked = run(tmp_path, **kw)
    assert 'From NWS' in text and 'DIRECT WATCH' in warn and asked == ['alerts', 'forecast']


def test_warnings_show_even_without_a_forecast(tmp_path):
    text, warn, asked = run(tmp_path, 60, None, nws_up=False)
    assert text == '' and 'FEED WATCH' in warn and asked == ['forecast']


def test_both_down_shows_nothing_and_does_not_crash(tmp_path):
    assert run(tmp_path, None, None, nws_up=False)[:2] == ('', '')
