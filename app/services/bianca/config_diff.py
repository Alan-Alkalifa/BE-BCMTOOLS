"""Field-level configuration differences, matched by stable item identity."""

from copy import deepcopy

MISSING = object()


def parameter_changes(
    before: dict, after: dict, previous_version: str, current_version: str
) -> list:
    changes = []

    def record(path, previous, current):
        if previous is not MISSING and current is not MISSING and previous == current:
            return
        kind = "added" if previous is MISSING else "removed" if current is MISSING else "changed"
        previous = None if previous is MISSING else deepcopy(previous)
        current = None if current is MISSING else deepcopy(current)
        changes.append(
            {
                "part": path[0],
                "path": path,
                "change": kind,
                "before": previous,
                "after": current,
                "previous_version": previous_version,
                "previous_value": previous,
                "current_version": current_version,
                "current_value": current,
            }
        )

    def walk(previous, current, path):
        if previous is MISSING or current is MISSING:
            record(path, previous, current)
        elif isinstance(previous, dict) and isinstance(current, dict):
            for key in dict.fromkeys([*previous, *current]):
                walk(previous.get(key, MISSING), current.get(key, MISSING), [*path, key])
        elif isinstance(previous, list) and isinstance(current, list):
            all_rows = [*previous, *current]
            identity = next(
                (
                    key
                    for key in ("code", "value", "score")
                    if all_rows
                    and all(isinstance(row, dict) and key in row for row in all_rows)
                ),
                None,
            )
            if identity:
                left = {str(row[identity]): row for row in previous}
                right = {str(row[identity]): row for row in current}
            elif all(isinstance(row, (str, int, float, bool)) for row in all_rows):
                left = {str(row): row for row in previous}
                right = {str(row): row for row in current}
            else:
                for index in range(max(len(previous), len(current))):
                    walk(
                        previous[index] if index < len(previous) else MISSING,
                        current[index] if index < len(current) else MISSING,
                        [*path, str(index + 1)],
                    )
                return
            for key in dict.fromkeys([*left, *right]):
                walk(left.get(key, MISSING), right.get(key, MISSING), [*path, key])
            # Inserting/removing a row shifts positions but is not a reorder of retained rows.
            retained_before = [key for key in left if key in right]
            retained_after = [key for key in right if key in left]
            if retained_before != retained_after:
                left_positions = {key: index + 1 for index, key in enumerate(left)}
                right_positions = {key: index + 1 for index, key in enumerate(right)}
                for key in retained_after:
                    record([*path, key, "@order"], left_positions[key], right_positions[key])
        else:
            record(path, previous, current)

    walk(before, after, [])
    return changes
