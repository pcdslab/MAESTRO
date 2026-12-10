"""Path spellings for matching against the filesystem. No Qt import, so claim_guard stays light."""

import os


def abs_and_real_paths(path_list, into: list[str] | None = None) -> list[str]:
    """Each non-empty path as an absolute path and as its fully resolved real path (symlinks
    followed, e.g. /private/var/... for /var/...), without duplicates, in order. Appended to
    `into` when given (entries already there are not repeated); that list is returned."""
    out = into if into is not None else []
    for p in path_list:
        if not p:
            continue
        for candidate in (os.path.abspath(str(p)), os.path.realpath(str(p))):
            if candidate not in out:
                out.append(candidate)
    return out
