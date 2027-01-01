# Battery history

**Why:** record when each switch gets new batteries and how long the old ones
lasted, as tado-data does. Reloading the cache used to overwrite the only
trace of earlier levels.

**Goals:** `battery-replaced` records a change (several switches at once, a
past date, an unknown date, an optional make); `battery-history` shows current
and past sets; each reload saves any level that has changed.

**Not included:** meter readings, season charts, averages, a scheduled job.
Nothing is written to the bridge.

**A change is never inferred.** A barely used switch can read 100% after more
than a year. Levels also wobble (82% to 94% in five minutes), so only a rise of
30 points or more prompts a suggestion.

## Approaches

1. **A separate file, following tado-data's approach** (chosen): atomic saves,
   a `.bak`, and a damaged file stops the command.
2. Inside the cache: less code, but the cache is meant to be disposable.
3. Sharing tado-data's code: its history is built around LOW warnings, while
   Hue reports a percentage.

## Details

- `stored_data/battery_history.json`, git-ignored, keyed by device ID.
- A lifespan runs from fitting to removal. `--before` marks the age as a
  minimum (`≥`). A set with no recorded date has no lifespan.
- Levels are divided between the old and new sets by date. On the day of the
  change itself, the new set starts where the level rises.
- A problem with the history never stops a reload; it is reported in yellow.
