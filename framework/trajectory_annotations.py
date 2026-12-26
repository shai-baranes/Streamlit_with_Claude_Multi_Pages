"""Evaluate trusted server definitions once per private trajectory and anchor their events."""
from math import isfinite
from numbers import Real

from framework.config import ELAPSED_COLUMN, MAX_POINTS
from framework.data import Dataset, prepared_result
from framework.trajectory import SECONDARY_TRAJECTORY_COLUMNS, TRAJECTORY_COLUMNS


def trajectory_annotations(dataset, route):
    # Keep the optional CSV reader off the normal player path.
    try:
        from trajectory_annotations import EVENTS
    except Exception as error:
        return [], [f"Could not load trajectory_annotations.py ({type(error).__name__})."]
    if not EVENTS:
        return [], []
    if not isinstance(dataset, Dataset):
        return [], ["The original CSV is unavailable for event calculations."]
    definitions = tuple(EVENTS)
    return prepared_result(
        dataset, dataset.frame, ("flight_annotations", len(route), definitions),
        lambda: _evaluate(dataset, route, definitions),
    )


def _evaluate(dataset, route, definitions):
    from framework.criteria import original_event_frame

    events, warnings = [], []
    available = set(dataset.available)
    available.add(ELAPSED_COLUMN)
    inputs = {ELAPSED_COLUMN}
    ready = []
    for function, columns in definitions:
        missing = sorted(set(columns) - available)
        if missing:
            warnings.append(f"{function.__name__} · Missing columns: {', '.join(missing)}")
        else:
            ready.append((function, columns))
            inputs.update(columns)
    if not ready:
        return events, warnings

    try:
        source = original_event_frame(dataset, sorted(inputs))
    except (OSError, ValueError) as error:
        # Keep private server paths out of the offline warning list.
        reason = "Could not read the original CSV." if isinstance(error, OSError) else str(error)
        return events, warnings + [f"{fn.__name__} · {reason}" for fn, _ in ready]

    times = route[ELAPSED_COLUMN].to_numpy(dtype=float)
    for function, columns in ready:
        name = function.__name__
        submitted = False
        if len(events) >= MAX_POINTS:
            warnings.append(f"{name} · Reached the chart limit of {MAX_POINTS:,} events.")
            continue

        def add_annotation(seconds, trajectory, text):
            nonlocal submitted
            submitted = True  # An event outside the displayed interval is still a match.
            try:
                anchor = _anchor(route, times, seconds, trajectory, text)
            except ValueError as error:
                warnings.append(f"{name} · {error}")
                return
            if anchor is not None:
                if len(events) >= MAX_POINTS:
                    raise ValueError(f"Reached the chart limit of {MAX_POINTS:,} events.")
                events.append(anchor)

        try:
            # Each function can use its own frame without changing later definitions.
            fields = list(dict.fromkeys((*columns, ELAPSED_COLUMN)))
            function(source[fields].copy(), add_annotation)
            if not submitted:
                warnings.append(f"{name} · No event was reported.")
        except IndexError:
            warnings.append(f"{name} · No matching reading at the requested index.")
        except KeyError as error:
            warnings.append(f"{name} · Missing or undeclared column {error}.")
        except Exception as error:
            warnings.append(f"{name} · {type(error).__name__}: {error}")
    return events, warnings


def _anchor(route, times, seconds, trajectory, text):
    if isinstance(seconds, bool) or not isinstance(seconds, Real) or not isfinite(seconds):
        raise ValueError("Event time must be a finite number of seconds.")
    if seconds < times[0] or seconds > times[-1]:
        return None
    if not isinstance(trajectory, str):
        raise ValueError("Choose MMC or SMC.")
    trajectory = trajectory.strip().upper()
    if trajectory == "MMC":
        columns = TRAJECTORY_COLUMNS[1:]
    elif trajectory == "SMC":
        columns = SECONDARY_TRAJECTORY_COLUMNS
        if not all(column in route for column in columns):
            raise ValueError("SMC trajectory unavailable.")
    else:
        raise ValueError("Choose MMC or SMC.")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Annotation text is empty.")

    # Use the first frame at a repeated timestamp and never divide by a zero interval.
    right = int(times.searchsorted(seconds))
    left = right if times[right] == seconds else right - 1
    fraction = 0 if left == right else (seconds - times[left]) / (times[right] - times[left])
    position = {}
    for axis, column in zip(("x", "y", "z"), columns):
        start, end = float(route[column].iat[left]), float(route[column].iat[right])
        position[axis] = float(start + fraction * (end - start))
    position["z"] /= 1000  # The Plotly scene uses kilometres.
    return dict(position, seconds=float(seconds), frame=right, trajectory=trajectory, text=text.strip())
