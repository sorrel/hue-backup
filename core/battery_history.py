"""The battery history: when each switch got new batteries, and its level over time.

Kept apart from the cache, because the cache can always be fetched again and
this can't. So a save never leaves a half-written file and keeps the previous
version as .bak, and a damaged file stops the command: reading it as empty
would let the next save overwrite the real history.

A change of batteries is only ever recorded by `battery-replaced`. The level
proves nothing either way: a barely used switch can read 100% for over a year.
"""

import json
import os
import shutil
from datetime import date
from pathlib import Path
from typing import NotRequired, TypedDict

import click

HISTORY_FILE = Path(__file__).parent.parent / 'stored_data' / 'battery_history.json'

# A rise of at least this many points suggests new batteries. Smaller ones
# happen on their own: a dimmer has gone from 82% to 94% within five minutes.
JUMP = 30


class Level(TypedDict):
    date: str  # ISO, like every date in the file
    percent: int


class PastBattery(TypedDict):
    """A set that has been taken out."""

    fitted: str | None  # None: unknown, so there is no lifespan
    replaced: str
    days: int | None
    minimum: bool  # the set was in for at least this long
    make: NotRequired[str]
    levels: NotRequired[list[Level]]


class SwitchHistory(TypedDict):
    """The batteries now in one switch, and every set taken out before them."""

    name: str
    fitted: NotRequired[str]  # absent until a change is recorded
    at_least: NotRequired[bool]  # fitted some time before that date
    make: NotRequired[str]
    levels: NotRequired[list[Level]]  # only when the level changed
    past_batteries: NotRequired[list[PastBattery]]


type BatteryHistory = dict[str, SwitchHistory]  # keyed by device ID


class AlreadyRecorded(Exception):
    """This change of batteries is in the history already."""


def load_history() -> BatteryHistory:
    """The saved history, empty if there is none yet."""
    try:
        return json.loads(HISTORY_FILE.read_text(encoding='utf-8')).get('switches', {})
    except FileNotFoundError:
        return {}
    except (ValueError, AttributeError) as error:
        raise click.ClickException(
            f"{HISTORY_FILE} is damaged, so the battery history has not been changed. "
            f"Restore it from {HISTORY_FILE.name}.bak. ({error})"
        ) from error


def save_history(history: BatteryHistory) -> None:
    """Save the history in one step, keeping the previous version as .bak."""
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = HISTORY_FILE.with_name(f'{HISTORY_FILE.name}.tmp')
    with open(temporary, 'w', encoding='utf-8') as f:
        json.dump({'switches': history}, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    if HISTORY_FILE.exists():
        shutil.copy2(HISTORY_FILE, HISTORY_FILE.with_name(f'{HISTORY_FILE.name}.bak'))
    os.replace(temporary, HISTORY_FILE)


def switch_names(devices: list[dict]) -> dict[str, str]:
    """The ID and name of each device that has buttons."""
    return {
        d['id']: d.get('metadata', {}).get('name', 'Unknown')
        for d in devices
        if any(s.get('rtype') == 'button' for s in d.get('services', []))
    }


def record_levels(
    devices: list[dict], device_power: list[dict], on: date
) -> list[tuple[str, int, int]]:
    """Save each switch's battery level, if it has changed since last time.

    Returns (name, old level, new level) for each switch whose level jumped,
    which may mean new batteries that haven't been recorded.
    """
    percents = {p.get('id'): p.get('power_state', {}).get('battery_level') for p in device_power}
    names = switch_names(devices)
    history = load_history()
    jumps = []
    changed = False

    for device in devices:
        if device.get('id') not in names:
            continue
        percent = next((percents.get(s.get('rid')) for s in device['services']
                        if s.get('rtype') == 'device_power'), None)
        if percent is None:
            continue
        name = names[device['id']]
        entry = history.setdefault(device['id'], {'name': name})
        levels = entry.setdefault('levels', [])
        last = levels[-1]['percent'] if levels else None
        if percent == last:
            continue
        if last is not None and percent - last >= JUMP:
            jumps.append((name, last, percent))
        entry['name'] = name
        levels.append({'date': on.isoformat(), 'percent': percent})
        changed = True

    if changed:
        save_history(history)
    return jumps


def _split_levels(levels: list[Level], changed_on: str) -> tuple[list[Level], list[Level]]:
    """Divide levels between the old batteries and the new ones.

    A level seen on the day itself could be either, so the new set starts
    where the level rises that day, and if it doesn't they are all the old set's.
    """
    for i, level in enumerate(levels):
        rose = i > 0 and level['percent'] > levels[i - 1]['percent']
        if level['date'] > changed_on or (level['date'] == changed_on and rose):
            return levels[:i], levels[i:]
    return levels, []


def record_replaced(
    device_id: str, name: str, on: date, make: str | None = None, at_least: bool = False
) -> PastBattery | None:
    """Record that a switch got new batteries on a date, and keep the old set.

    With at_least, the batteries now in the switch went in some time before
    that date, so their age is only ever a minimum.

    Returns the record of the old set, or None if nothing was known about it.
    Raises AlreadyRecorded for a repeat.
    """
    history = load_history()
    entry = history.get(device_id, {'name': name})
    day = on.isoformat()
    fitted = entry.get('fitted')

    if fitted == day:
        raise AlreadyRecorded(name)
    if fitted and at_least:
        raise click.ClickException(
            f"{name} already has batteries recorded from {fitted}. Use --date for a later change.")
    if fitted and day < fitted:
        raise click.ClickException(
            f"{name} has batteries recorded from {fitted}, which is later than {day}.")

    new_entry: SwitchHistory = {'name': name, 'fitted': day}
    if at_least:
        new_entry['at_least'] = True
    if make and make.strip():
        new_entry['make'] = make.strip()

    levels = entry.get('levels', [])
    # Nothing says when a set of unknown date went in, so its levels all stay with it.
    old_levels, new_levels = ([], levels) if at_least else _split_levels(levels, day)
    if new_levels:
        new_entry['levels'] = new_levels

    past = list(entry.get('past_batteries', []))
    retired: PastBattery | None = None
    if fitted or old_levels:
        retired = {
            'fitted': fitted,
            'replaced': day,
            'days': (on - date.fromisoformat(fitted)).days if fitted else None,
            'minimum': not fitted or entry.get('at_least', False),
        }
        if 'make' in entry:
            retired['make'] = entry['make']
        if old_levels:
            retired['levels'] = old_levels
        past.append(retired)
    if past:
        new_entry['past_batteries'] = past

    history[device_id] = new_entry
    save_history(history)
    return retired
