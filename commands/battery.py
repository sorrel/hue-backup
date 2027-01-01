"""Battery commands: record new batteries in a switch, and show the history."""

import difflib
import re
from datetime import date

import click

from core.battery_history import (
    AlreadyRecorded,
    load_history,
    record_replaced,
    switch_names,
)
from models.utils import display_width, get_cache_controller

NO_VALUE = '—'
DAY = click.DateTime(formats=['%Y-%m-%d'])


def today() -> date:
    """Today's date, in one place so that tests can set it."""
    return date.today()


def _squash(text: str) -> str:
    """Lower-case, without spaces or punctuation."""
    return re.sub(r'[^a-z0-9]', '', text.lower())


def match_switches(query: str, names: list[str]) -> tuple[list[str], bool]:
    """Find the switches a rough name could mean.

    Tries the exact name, then names containing it, then close spellings.
    Returns the names, and whether they are only close spellings.
    """
    wanted = _squash(query)
    if not wanted:
        return [], False
    exact = [n for n in names if _squash(n) == wanted]
    if exact:
        return exact, False
    containing = [n for n in names if wanted in _squash(n)]
    if containing:
        return containing, False

    def score(name: str) -> float:
        return max(difflib.SequenceMatcher(None, wanted, _squash(part)).ratio()
                   for part in [name, *name.split()])

    scores = {n: score(n) for n in names}
    best = max(scores.values(), default=0)
    return ([n for n, s in scores.items() if s == best] if best >= 0.75 else []), True


def _resolve(query: str, switches: dict[str, str]) -> str:
    """Turn a rough name into one device ID, or stop with an explanation."""
    found, close = match_switches(query, list(switches.values()))
    ids = [i for i, n in switches.items() if n in found]
    if not ids:
        raise click.ClickException(
            f'No switch matches "{query}". Switches: {", ".join(sorted(switches.values()))}.')
    if len(ids) > 1:
        raise click.ClickException(
            f'"{query}" could be {", ".join(switches[i] for i in ids)}. Be more specific.')
    if close:
        click.confirm(f'Did you mean {found[0]}?', default=True, abort=True)
    return ids[0]


@click.command()
@click.argument('switches', nargs=-1, required=True, metavar='SWITCH...')
@click.option('--date', 'on', type=DAY, help='Day you changed them (YYYY-MM-DD). Defaults to today.')
@click.option('--before', type=DAY,
              help="For batteries already in, when you don't know the day: "
                   'they went in some time before this date.')
@click.option('--make', help='Make of the new batteries.')
def battery_replaced_command(switches, on, before, make):
    """Record that you have put new batteries in one or more switches.

    Give each switch's name, roughly. This only writes to the local battery
    history; nothing on the bridge changes.

    \b
    Examples:
      hue battery-replaced lounge
      hue battery-replaced dining office --date 2026-12-31 --make Duracell
      hue battery-replaced sparkles --before 2026-01-01
    """
    if on and before:
        raise click.UsageError('Use --date or --before, not both.')
    day = (on or before).date() if on or before else today()
    if day > today():
        raise click.BadParameter("can't be in the future.",
                                 param_hint='--before' if before else '--date')

    controller = get_cache_controller()
    if not controller:
        raise click.ClickException("Couldn't read the list of switches.")
    names = switch_names(controller.get_devices())
    # Every name is settled before anything is saved.
    chosen = list(dict.fromkeys(_resolve(query, names) for query in switches))
    width = max(display_width(names[i]) for i in chosen)

    for device_id in chosen:
        name = names[device_id]
        label = click.style(name, bold=True) + ' ' * (width - display_width(name))
        try:
            retired = record_replaced(device_id, name, day, make, at_least=bool(before))
        except AlreadyRecorded:
            click.echo(f"  {label}  already recorded for {day:%d/%m/%Y}; nothing changed")
            continue
        when = f"{'in since before' if before else 'new batteries on'} {day:%d/%m/%Y}"
        lasted = ''
        if retired and retired['days'] is not None:
            lasted = f"; the old set was in for {_days(retired['days'], retired['minimum'])}"
        click.echo(f"{click.style('✓', fg='green')} {label}  {when}{lasted}")


def _days(days: int | None, minimum: bool) -> str:
    """An age or lifespan, with ≥ when it is only a minimum."""
    if days is None:
        return 'unknown'
    return f"{'≥' if minimum else ''}{days}d"


def _uk_date(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime('%d/%m/%Y') if iso else 'unknown'


def _level_colour(percent: str) -> str:
    """Green, yellow or red for a level such as "82%"."""
    if percent == NO_VALUE:
        return 'bright_black'
    value = int(percent.rstrip('%'))
    return 'green' if value > 50 else 'yellow' if value > 20 else 'bright_red'


def _last_level(record) -> str:
    levels = record.get('levels')
    return f"{levels[-1]['percent']}%" if levels else NO_VALUE


def _table(title: str, headers: list[str], rows: list[list[str]], colours: list) -> None:
    """Print a titled table. Each colour is a name, or a function of the cell's text."""
    widths = [max(display_width(row[i]) for row in [headers, *rows]) for i in range(len(headers))]

    def line(cells, style):
        return ' │ '.join(style(i, c) + ' ' * (widths[i] - display_width(c))
                          for i, c in enumerate(cells))

    def cell(i, text):
        if text in (NO_VALUE, 'unknown', 'not recorded'):
            return click.style(text, fg='bright_black')
        colour = colours[i](text) if callable(colours[i]) else colours[i]
        return click.style(text, fg=colour, bold=i == 0)

    click.secho(title, fg='cyan', bold=True)
    click.echo()
    click.echo(line(headers, lambda i, t: click.style(t, fg='cyan')))
    click.secho('─┼─'.join('─' * w for w in widths), fg='bright_black')
    for row in rows:
        click.echo(line(row, cell))


@click.command()
def battery_history_command():
    """Show when each switch got its batteries, and how long past sets lasted.

    Levels are the last ones seen by a reload. ≥ marks a minimum: the
    batteries went in some time before the recorded date.

    \b
    Example:
      hue battery-history
    """
    history = load_history()
    controller = get_cache_controller()
    if controller:
        history = load_history()  # a stale cache has just been reloaded, which saves levels
        for device_id, name in switch_names(controller.get_devices()).items():
            history.setdefault(device_id, {'name': name})['name'] = name
    entries = sorted(history.values(), key=lambda e: e['name'].lower())
    if not entries:
        click.echo('No switches found.')
        return

    fitted_rows, past_rows = [], []
    for entry in entries:
        fitted = entry.get('fitted')
        at_least = entry.get('at_least', False)
        age = (today() - date.fromisoformat(fitted)).days if fitted else None
        fitted_rows.append([
            entry['name'],
            ('before ' if at_least else '') + _uk_date(fitted) if fitted else 'not recorded',
            _days(age, at_least) if fitted else NO_VALUE,
            _last_level(entry),
            entry.get('make', NO_VALUE),
        ])
        for past in entry.get('past_batteries', []):
            past_rows.append([
                entry['name'], _uk_date(past['fitted']), _uk_date(past['replaced']),
                _days(past['days'], past['minimum']), _last_level(past),
                past.get('make', NO_VALUE),
            ])

    click.echo()
    _table('Batteries now fitted', ['Switch', 'Fitted', 'Age', 'Level', 'Make'],
           fitted_rows, ['white', 'white', 'bright_cyan', _level_colour, 'bright_blue'])
    click.echo()
    if past_rows:
        _table('Replaced batteries',
               ['Switch', 'Fitted', 'Replaced', 'Lasted', 'Last level', 'Make'], past_rows,
               ['white', 'white', 'white', 'bright_cyan', _level_colour, 'bright_blue'])
    else:
        click.secho('No past sets yet: a lifespan is saved the next time a recorded set is changed.',
                    fg='bright_black')
    click.echo()
