"""Tests for the battery history: recording changes, levels over time, and the report."""

import json
from datetime import date
from unittest.mock import MagicMock, patch

import click
import pytest
from click.testing import CliRunner

from commands.battery import battery_history_command, battery_replaced_command, match_switches
from core import battery_history as bh
from core.cache import reload_cache

TODAY = date(2027, 1, 1)
NAMES = {'dev1': 'Dining Room', 'dev2': 'The Sparkles', 'dev3': 'D Bedroom Dimmer',
         'dev4': 'B Bedroom Dimmer'}


def device(device_id, name, buttons=True):
    services = [{'rtype': 'device_power', 'rid': f'p-{device_id}'}]
    if buttons:
        services.append({'rtype': 'button', 'rid': f'b-{device_id}'})
    return {'id': device_id, 'metadata': {'name': name}, 'services': services}


def power(device_id, level):
    state = {} if level is None else {'battery_level': level, 'battery_state': 'normal'}
    return {'id': f'p-{device_id}', 'power_state': state}


def see(level, on, device_id='dev1'):
    return bh.record_levels([device(device_id, NAMES[device_id])], [power(device_id, level)], on)


@pytest.fixture
def run(monkeypatch):
    """Run a battery command on TODAY with the switches in NAMES."""
    controller = MagicMock()
    controller.get_devices.return_value = [device(i, n) for i, n in NAMES.items()]
    monkeypatch.setattr('commands.battery.get_cache_controller', lambda *a: controller)
    monkeypatch.setattr('commands.battery.today', lambda: TODAY)

    def invoke(command, *args, **kwargs):
        return CliRunner().invoke(command, list(args), **kwargs)
    return invoke


class TestLevels:
    def test_only_changes_are_saved(self):
        see(90, date(2026, 12, 1))
        see(90, date(2026, 12, 2))
        see(88, date(2026, 12, 3))

        assert bh.load_history()['dev1']['levels'] == [
            {'date': '2026-12-01', 'percent': 90}, {'date': '2026-12-03', 'percent': 88}]

    def test_unchanged_levels_do_not_rewrite_the_file(self, history_file):
        see(90, date(2026, 12, 1))
        before = history_file.stat().st_mtime_ns
        see(90, date(2026, 12, 2))
        assert history_file.stat().st_mtime_ns == before

    def test_devices_without_buttons_or_level_are_ignored(self, history_file):
        bh.record_levels([device('cam', 'Snoopy', buttons=False), device('dev1', 'Dining Room')],
                         [power('cam', 50), power('dev1', None)], TODAY)
        assert not history_file.exists()

    def test_jump_is_reported_but_never_recorded(self):
        see(20, date(2026, 12, 1))
        assert see(100, date(2026, 12, 2)) == [('Dining Room', 20, 100)]
        entry = bh.load_history()['dev1']
        assert 'fitted' not in entry and 'past_batteries' not in entry

    def test_small_rise_is_not_reported(self):
        see(82, date(2026, 12, 1))
        assert see(94, date(2026, 12, 2)) == []

    def test_no_jump_reported_once_the_change_is_recorded(self):
        see(20, date(2026, 12, 1))
        bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 2))
        assert see(100, date(2026, 12, 3)) == []


class TestReplaced:
    def test_first_change_saves_no_lifespan(self):
        assert bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 31), make='Duracell') is None
        assert bh.load_history()['dev1'] == {
            'name': 'Dining Room', 'fitted': '2026-12-31', 'make': 'Duracell'}

    def test_second_change_keeps_the_old_set(self):
        bh.record_replaced('dev1', 'Dining Room', date(2026, 1, 1), make='Duracell')
        see(40, date(2026, 6, 1))
        retired = bh.record_replaced('dev1', 'Dining Room', date(2026, 7, 1))

        assert retired == {'fitted': '2026-01-01', 'replaced': '2026-07-01', 'days': 181,
                           'minimum': False, 'make': 'Duracell',
                           'levels': [{'date': '2026-06-01', 'percent': 40}]}
        entry = bh.load_history()['dev1']
        assert entry['past_batteries'] == [retired]
        assert 'levels' not in entry and 'make' not in entry

    def test_backdated_change_splits_levels(self):
        see(30, date(2026, 12, 20))
        see(100, date(2027, 1, 1))
        bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 31))

        entry = bh.load_history()['dev1']
        assert entry['levels'] == [{'date': '2027-01-01', 'percent': 100}]
        # A set of unknown age has no lifespan, but its levels are still worth keeping.
        assert entry['past_batteries'] == [
            {'fitted': None, 'replaced': '2026-12-31', 'days': None, 'minimum': True,
             'levels': [{'date': '2026-12-20', 'percent': 30}]}]

    def test_levels_on_the_day_split_where_they_rise(self):
        see(20, TODAY)
        see(100, TODAY)
        bh.record_replaced('dev1', 'Dining Room', TODAY)
        entry = bh.load_history()['dev1']
        assert [r['percent'] for r in entry['levels']] == [100]
        assert [r['percent'] for r in entry['past_batteries'][0]['levels']] == [20]

    def test_repeat_changes_nothing(self):
        bh.record_replaced('dev1', 'Dining Room', TODAY)
        with pytest.raises(bh.AlreadyRecorded):
            bh.record_replaced('dev1', 'Dining Room', TODAY)

    def test_earlier_than_the_current_set_is_refused(self):
        bh.record_replaced('dev1', 'Dining Room', TODAY)
        with pytest.raises(click.ClickException, match='2027-01-01'):
            bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 1))

    def test_unknown_fitting_date_gives_a_minimum(self):
        bh.record_replaced('dev2', 'The Sparkles', date(2026, 1, 1), at_least=True)
        retired = bh.record_replaced('dev2', 'The Sparkles', TODAY)
        assert (retired['days'], retired['minimum']) == (365, True)

    def test_unknown_date_is_refused_once_a_date_is_known(self):
        bh.record_replaced('dev2', 'The Sparkles', date(2026, 1, 1))
        with pytest.raises(click.ClickException, match='--date'):
            bh.record_replaced('dev2', 'The Sparkles', TODAY, at_least=True)


class TestFile:
    def test_previous_version_is_kept(self, history_file):
        see(90, date(2026, 12, 1))
        see(80, date(2026, 12, 2))
        backup = json.loads((history_file.parent / 'battery_history.json.bak').read_text())
        assert [r['percent'] for r in backup['switches']['dev1']['levels']] == [90]

    def test_damaged_file_is_never_overwritten(self, history_file):
        history_file.parent.mkdir()
        history_file.write_text('{oops')
        with pytest.raises(click.ClickException, match='damaged'):
            see(90, TODAY)
        assert history_file.read_text() == '{oops'


class TestReload:
    @staticmethod
    def _controller(level):
        controller = MagicMock(api_token='t', config={})
        controller.get_devices.return_value = [device('dev1', 'Dining Room')]
        controller.get_device_power.return_value = [power('dev1', level)]
        return controller

    @patch('core.cache.save_config')
    def test_reload_saves_levels_and_suggests_recording_a_change(self, _save, capsys):
        see(20, date(2026, 12, 1))
        assert reload_cache(self._controller(100)) is True
        assert bh.load_history()['dev1']['levels'][-1]['percent'] == 100
        out = capsys.readouterr().out
        assert '20% to 100%' in out and 'hue battery-replaced' in out

    @patch('core.cache.save_config')
    def test_damaged_history_does_not_stop_a_reload(self, _save, history_file, capsys):
        history_file.parent.mkdir()
        history_file.write_text('{oops')
        assert reload_cache(self._controller(100)) is True
        assert 'damaged' in capsys.readouterr().out


class TestMatching:
    @pytest.mark.parametrize('query, expected, close', [
        ('dining-room', ['Dining Room'], False),
        ('sparkles', ['The Sparkles'], False),
        ('b bed', ['B Bedroom Dimmer'], False),
        ('bedroom', ['D Bedroom Dimmer', 'B Bedroom Dimmer'], False),
        ('sparkels', ['The Sparkles'], True),
        ('garage', [], True),
        ('!', [], False),
    ])
    def test_rough_names(self, query, expected, close):
        assert match_switches(query, list(NAMES.values())) == (expected, close)


class TestCommands:
    def test_several_switches_at_once(self, run):
        result = run(battery_replaced_command, 'dining', 'd bed', 'b bed', '--date', '2026-12-31')
        assert result.exit_code == 0, result.output
        history = bh.load_history()
        assert {history[i]['fitted'] for i in ('dev1', 'dev3', 'dev4')} == {'2026-12-31'}

    def test_one_bad_name_records_nothing(self, run, history_file):
        result = run(battery_replaced_command, 'dining', 'garage')
        assert result.exit_code != 0
        assert 'Dining Room' in result.output
        assert not history_file.exists()

    def test_ambiguous_name_is_refused(self, run, history_file):
        result = run(battery_replaced_command, 'bedroom')
        assert result.exit_code != 0 and 'B Bedroom Dimmer' in result.output
        assert not history_file.exists()

    def test_close_spelling_asks_first(self, run, history_file):
        result = run(battery_replaced_command, 'sparkels', input='n\n')
        assert result.exit_code != 0
        assert not history_file.exists()

    @pytest.mark.parametrize('args', [
        ('--date', '2027-01-02'), ('--before', '2027-01-02'),
        ('--date', '2026-12-01', '--before', '2026-12-01')])
    def test_bad_dates_are_refused(self, run, history_file, args):
        assert run(battery_replaced_command, 'dining', *args).exit_code == 2
        assert not history_file.exists()

    def test_repeat_says_so(self, run):
        run(battery_replaced_command, 'dining')
        result = run(battery_replaced_command, 'dining')
        assert result.exit_code == 0 and 'nothing changed' in result.output

    def test_history_report(self, run):
        bh.record_replaced('dev1', 'Dining Room', date(2026, 1, 1), make='Duracell')
        see(40, date(2026, 6, 1))
        bh.record_replaced('dev1', 'Dining Room', date(2026, 7, 1))
        bh.record_replaced('dev2', 'The Sparkles', date(2026, 1, 1), at_least=True)
        see(95, TODAY, 'dev2')

        out = run(battery_history_command).output
        lines = {name: [l for l in out.splitlines() if name in l] for name in NAMES.values()}
        assert '184d' in lines['Dining Room'][0]
        assert all(t in lines['Dining Room'][1] for t in ('181d', '40%', 'Duracell'))
        assert '≥365d' in lines['The Sparkles'][0] and '95%' in lines['The Sparkles'][0]
        assert 'not recorded' in lines['D Bedroom Dimmer'][0]

    def test_history_columns_line_up(self, run):
        bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 31))
        rows = [l for l in run(battery_history_command).output.splitlines() if '│' in l]
        assert len({tuple(i for i, c in enumerate(r) if c == '│') for r in rows}) == 1

    def test_history_works_without_the_bridge(self, run, monkeypatch):
        bh.record_replaced('dev1', 'Dining Room', date(2026, 12, 31))
        monkeypatch.setattr('commands.battery.get_cache_controller', lambda *a: None)
        result = run(battery_history_command)
        assert result.exit_code == 0 and 'Dining Room' in result.output
