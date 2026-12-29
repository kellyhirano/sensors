"""Runs the real sign.pl with stub modules: it must send when the picture or any message changes, and only then."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / 'sign' / 'sign.pl'
# Each step is one pass of the loop. The stub sleep() moves to the next step and exits after the last.
WEATHER = '''package Weather; use JSON::PP; our ($i, $steps);
BEGIN { $i = 0; $steps = decode_json($ENV{STEPS}); no warnings;
  *CORE::GLOBAL::sleep = sub { print STDOUT "|"; exit 0 if ++$i >= @$steps };
  *CORE::GLOBAL::localtime = sub { my @t = CORE::localtime($_[0] // time); $t[2] = $steps->[$i]{hour} // 12; wantarray ? @t : "now" } }
sub new { bless {}, shift } sub updateData {}
sub getARForecastText { [ ($steps->[$i]{forecast} // "long enough forecast " x 3) ] }
sub getWarningText { [ @{ $steps->[$i]{warn} // [] } ] }
our $AUTOLOAD; sub AUTOLOAD { $AUTOLOAD =~ /Forecast/ ? ["1", "2", "3", "4"] : 1 } 1;'''
STUBS = {
    'Weather.pm': WEATHER,
    'PurpleAir.pm': 'package PurpleAir; sub new { bless {}, shift } sub getWarningText { "" } sub getAQI { 1 } sub getLastHourAQI { 0 } 1;',
    'FontRender.pm': 'package FontRender; sub new { bless {}, shift } sub renderTwoStrings { $Weather::steps->[$Weather::i]{pic} // "same" } 1;',
    'CustomMessage.pm': 'package CustomMessage; sub new { bless {}, shift } sub getMessages { @{ $Weather::steps->[$Weather::i]{custom} // [] } } 1;',
    'Device/MiniLED.pm': 'package Device::MiniLED; sub new { bless {}, shift } sub addMsg { 1 } sub addPix { 1 } sub send { print STDOUT "S" } 1;',
}
pytestmark = pytest.mark.skipif(not shutil.which('perl'), reason='needs perl')


def sends(tmp_path, *steps):
    """Returns one 'S' (sent) or '' (not sent) per step."""
    for name, body in {**STUBS, '../sign.pl': re.sub(r"(?m)^use lib .*$", '', SCRIPT.read_text())}.items():
        f = tmp_path / 'lib' / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    env = {**os.environ, 'PERL5LIB': str(tmp_path / 'lib'), 'STEPS': json.dumps(steps), 'SIGN_HEARTBEAT_URL': ''}
    r = subprocess.run(['perl', 'sign.pl'], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = r.stdout.split('|')[:-1]
    assert len(got) == len(steps), r.stdout + r.stderr
    return got


def test_no_change_is_sent_once(tmp_path):
    assert sends(tmp_path, {}, {}, {}) == ['S', '', '']


def test_a_warning_appearing_changing_or_clearing_is_sent(tmp_path):
    assert sends(tmp_path, {}, {'warn': ['A']}, {'warn': ['A']}, {'warn': ['A', 'B']}, {'warn': ['B']}, {}, {}) == \
        ['S', 'S', '', 'S', 'S', 'S', '']


def test_picture_forecast_and_custom_messages_are_sent(tmp_path):
    assert sends(tmp_path, {}, {'pic': 'new'}, {'pic': 'new', 'custom': ['Hi']}, {'pic': 'new', 'custom': ['Hi'], 'forecast': 'x' * 50}) == \
        ['S', 'S', 'S', 'S']


def test_blanks_once_at_night_and_redraws_in_the_morning(tmp_path):
    assert sends(tmp_path, {'hour': 23}, {'hour': 0}, {'hour': 1}, {'hour': 6}, {'hour': 6}) == ['S', 'S', '', 'S', '']
