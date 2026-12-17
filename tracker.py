"""Compare Git branches using cherry-pick -x commit-message references."""

import argparse
import base64
import curses
import os
import re
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path


PICK_REFERENCE = re.compile(
    r"^\(cherry picked from commit ([0-9a-f]{40}|[0-9a-f]{64})\)[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)
FORWARD = "Picked to release"
REVERSE = "Picked to source"
BOTH = "Picked both ways"
MISSING = "Missing"
RELEASE_ONLY = "Release only"
VIEWS = ("All", MISSING, "Matched", RELEASE_ONLY)
DATE_WIDTH = 10
STATUS_WIDTH = 17
SHA_WIDTH = 10
FIRST_TABLE_ROW = 8
MIN_TABLE_WIDTH = 59
MIN_TABLE_HEIGHT = 13
REFRESH_INTERVAL = 1


class GitError(Exception):
    pass


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    date: str
    picks: tuple[str, ...]
    is_merge: bool
    body: str = ""


@dataclass(frozen=True)
class Row:
    source: Commit | None
    release: Commit | None
    status: str


def git(repo: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True,
            encoding="utf-8", errors="replace", check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        raise GitError(detail.strip()) from error
    return result.stdout


def branches(repo: Path) -> dict[str, str]:
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise GitError("This is a shallow repository. Fetch its full history before comparing.")
    refs_by_name = {}
    for line in git(
        repo, "for-each-ref", "--format=%(refname)%09%(symref)",
        "refs/heads", "refs/remotes",
    ).splitlines():
        ref, _, symbolic = line.partition("\t")
        if not symbolic:
            name = ref.split("/", 2)[2]
            refs_by_name.setdefault(name, []).append(ref)
    # Show the full names only when a local and a remote branch share a short name.
    result = {ref: ref for refs in refs_by_name.values() if len(refs) > 1 for ref in refs}
    for name, refs in refs_by_name.items():
        if len(refs) == 1:
            result[refs[0] if name in result else name] = refs[0]
    return result


def read_commits(repo: Path, left: str, right: str) -> list[Commit]:
    output = git(
        repo, "log", "--topo-order", "-z", "--format=%H%x00%P%x00%s%x00%cs%x00%b",
        f"{left}..{right}", "--",
    )
    if not output:
        return []
    fields = iter(output[:-1].split("\0"))
    return [
        Commit(sha, subject, date, tuple(ref.lower() for ref in PICK_REFERENCE.findall(body)),
               len(parents.split()) > 1, body)
        for sha, parents, subject, date, body in zip(
            fields, fields, fields, fields, fields, strict=True
        )
    ]


def branch_tips(repo: Path, source_ref: str, release_ref: str) -> tuple[str, str]:
    return (
        git(repo, "rev-parse", "--verify", f"{source_ref}^{{commit}}").strip(),
        git(repo, "rev-parse", "--verify", f"{release_ref}^{{commit}}").strip(),
    )


def compare(repo: Path, source_tip: str, release_tip: str) -> list[Row]:
    return match_commits(
        read_commits(repo, release_tip, source_tip),
        read_commits(repo, source_tip, release_tip),
    )


def match_commits(source: list[Commit], release: list[Commit]) -> list[Row]:
    source_ids = {commit.sha for commit in source}
    release_by_id = {commit.sha: commit for commit in release}
    forward = {}
    for commit in release:
        for picked in dict.fromkeys(commit.picks):
            if picked in source_ids:
                forward.setdefault(picked, []).append(commit.sha)

    rows = []
    matched_release = set()
    for commit in source:
        picked_to_release = forward.get(commit.sha, [])
        picked_to_source = [sha for sha in commit.picks if sha in release_by_id]
        if not picked_to_release and not picked_to_source:
            rows.append(Row(commit, None, MISSING))
            continue
        for sha in dict.fromkeys([*picked_to_release, *picked_to_source]):
            if sha in picked_to_release and sha in picked_to_source:
                status = BOTH
            elif sha in picked_to_release:
                status = FORWARD
            else:
                status = REVERSE
            rows.append(Row(commit, release_by_id[sha], status))
            matched_release.add(sha)

    rows.extend(Row(None, commit, RELEASE_ONLY) for commit in release
                if commit.sha not in matched_release)
    return rows


def put(screen, y, x, value, width, style=0):
    height, columns = screen.getmaxyx()
    remaining = min(width, columns - x - 1)
    if not 0 <= y < height or remaining <= 0:
        return
    rendered = []
    for char in value:
        if unicodedata.category(char).startswith("C"):
            char = " "
        size = 0 if unicodedata.combining(char) else 1
        if unicodedata.east_asian_width(char) in ("F", "W"):
            size = 2
        if size > remaining:
            break
        rendered.append(char)
        remaining -= size
    screen.addstr(y, x, "".join(rendered), style)


def terminal_styles():
    colors = {
        "Source": curses.COLOR_CYAN,
        "Release": curses.COLOR_MAGENTA,
        "Border": curses.COLOR_BLUE,
        MISSING: curses.COLOR_RED,
        "Matched": curses.COLOR_GREEN,
        RELEASE_ONLY: curses.COLOR_YELLOW,
    }
    styles = dict.fromkeys(colors, curses.A_BOLD)
    if curses.has_colors() and curses.COLORS >= 8 and curses.COLOR_PAIRS > len(colors):
        try:
            curses.use_default_colors()
            background = -1
        except (AttributeError, curses.error):
            background = curses.COLOR_BLACK
        for index, (name, color) in enumerate(colors.items(), 1):
            curses.init_pair(index, color, background)
            styles[name] |= curses.color_pair(index)
    for status in (FORWARD, REVERSE, BOTH):
        styles[status] = styles["Matched"]
    styles["All"] = styles["Source"]
    return styles


def choose_branch(screen, title, names, accent, default=None):
    query = ""
    cursor = names.index(default) if default in names else 0
    while True:
        options = [name for name in names if query.casefold() in name.casefold()]
        height, width = screen.getmaxyx()
        cursor = min(cursor, max(0, len(options) - 1))
        capacity = max(1, height - 5)
        offset = max(0, cursor - capacity + 1)
        screen.erase()
        put(screen, 0, 1, title, width, accent)
        put(screen, 2, 1, f"Filter: {query}", width)
        if not options:
            put(screen, 3, 1, "No matching branches", width)
        for index, option in enumerate(options[offset:offset + capacity], offset):
            style = accent | curses.A_REVERSE if index == cursor else 0
            put(screen, index - offset + 3, 1, option, width, style)
        put(screen, height - 1, 1, "↑/↓ Select  Enter Confirm  Esc Back", width)
        screen.refresh()

        key = screen.get_wch()
        if key == "\x1b":
            return None
        if key in ("\n", "\r", curses.KEY_ENTER) and options:
            return options[cursor]
        if key == curses.KEY_UP:
            cursor = max(0, cursor - 1)
        elif key == curses.KEY_DOWN:
            cursor += 1
        elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            query = query[:-1]
            cursor = 0
        elif isinstance(key, str) and key.isprintable():
            query += key
            cursor = 0


def draw_commit(screen, y, start, end, commit, split, style):
    if commit is None:
        put(screen, y, start, "—", 1, style)
        return
    sha = commit.sha[:SHA_WIDTH]
    subject = f"[merge] {commit.subject}" if commit.is_merge else commit.subject
    if split:
        put(screen, y, start, sha, SHA_WIDTH, style)
        start += SHA_WIDTH + 1
        put(screen, y, start, subject, end - start, style)
    else:
        put(screen, y, start, f"{sha}  {subject}", end - start, style)


def show_details(screen, row, styles):
    while True:
        screen.erase()
        _, width = screen.getmaxyx()
        put(screen, 0, 1, row.status, width, styles[row.status])
        y = 2
        for label, commit in (("Source", row.source), ("Release", row.release)):
            heading = f"{label} · {commit.date}" if commit else label
            put(screen, y, 1, heading, width, styles[label])
            y += 1
            sha = commit.sha if commit else "—"
            line_width = max(1, width - 2)
            for start in range(0, len(sha), line_width):
                put(screen, y, 1, sha[start:start + line_width], width)
                y += 1
            if commit:
                put(screen, y, 1, commit.subject, width)
            y += 2
        put(screen, y, 1, "Press any key to return", width)
        screen.refresh()
        if screen.get_wch() != curses.KEY_RESIZE:
            return


def draw_rule(screen, y, right, left_corner, right_corner, junctions, style, stroke="─"):
    line = [left_corner] + [stroke] * (right - 1) + [right_corner]
    for column, char in junctions.items():
        line[column] = char
    put(screen, y, 0, "".join(line), right + 1, style)


def draw_table(screen, width, source, release, visible, offset, cursor, styles):
    right = width - 2
    status_edge = right - STATUS_WIDTH - 1
    middle = status_edge // 2
    source_date = middle - DATE_WIDTH - 1
    release_date = status_edge - DATE_WIDTH - 1
    split = min(source_date - 1, release_date - middle - 1) >= 24
    hash_edges = (SHA_WIDTH + 1, middle + SHA_WIDTH + 1) if split else ()
    date_edges = (source_date, release_date)
    group_edges = (middle, status_edge)
    frame_edges = (0, *group_edges, right)
    inner_edges = (*date_edges, *hash_edges)
    border = styles["Border"]

    draw_rule(screen, 3, right, "╔", "╗", dict.fromkeys(group_edges, "╦"), border, stroke="═")
    for x in frame_edges:
        put(screen, 4, x, "║", 1, border)
    put(screen, 4, 1, f"Source · {source}", middle - 1, styles["Source"])
    put(screen, 4, middle + 1, f"Release · {release}", status_edge - middle - 1, styles["Release"])
    put(screen, 4, status_edge + 1, "Status", STATUS_WIDTH, curses.A_BOLD)

    draw_rule(screen, 5, status_edge, "╟", "╢", dict.fromkeys(date_edges, "┬") | {middle: "╫"}, border)
    put(screen, 5, right, "║", 1, border)
    for x in frame_edges:
        put(screen, 6, x, "║", 1, border)
    for x in date_edges:
        put(screen, 6, x, "│", 1, border)
    put(screen, 6, 1, "Commit", source_date - 1, styles["Source"])
    put(screen, 6, source_date + 1, "Date", DATE_WIDTH, styles["Source"])
    put(screen, 6, middle + 1, "Commit", release_date - middle - 1, styles["Release"])
    put(screen, 6, release_date + 1, "Date", DATE_WIDTH, styles["Release"])

    junctions = dict.fromkeys(group_edges, "╫") | dict.fromkeys(date_edges, "┼" if visible else "┴")
    if visible:
        junctions.update(dict.fromkeys(hash_edges, "┬"))
    draw_rule(screen, 7, right, "╟", "╢", junctions, border)
    if not visible:
        message = "No commits in this view"
        if len(message) >= middle:
            message = "No commits"
        put(screen, FIRST_TABLE_ROW, 1, message, middle - 1)
        for x in frame_edges:
            put(screen, FIRST_TABLE_ROW, x, "║", 1, border)
    for index, row in enumerate(visible, offset):
        y = FIRST_TABLE_ROW + index - offset
        for x in frame_edges:
            put(screen, y, x, "║", 1, border)
        for x in inner_edges:
            put(screen, y, x, "│", 1, border)
        style = curses.A_REVERSE if index == cursor else 0
        draw_commit(screen, y, 1, source_date, row.source, split, style)
        draw_commit(screen, y, middle + 1, release_date, row.release, split, style)
        put(screen, y, source_date + 1, row.source.date if row.source else "—", DATE_WIDTH, style)
        put(screen, y, release_date + 1, row.release.date if row.release else "—", DATE_WIDTH, style)
        put(screen, y, status_edge + 1, row.status, STATUS_WIDTH, style | styles[row.status])

    bottom = FIRST_TABLE_ROW + max(1, len(visible))
    junctions = dict.fromkeys(group_edges, "╩")
    if visible:
        junctions.update(dict.fromkeys(inner_edges, "╧"))
    draw_rule(screen, bottom, right, "╚", "╝", junctions, border, stroke="═")


def search_rows(rows, query):
    needle = query.strip().casefold()
    if not needle:
        return rows
    return [
        row for row in rows
        if any(
            needle in f"{commit.sha}\n{commit.subject}\n{commit.body}".casefold()
            for commit in (row.source, row.release) if commit
        )
    ]


def copy_hash(sha):
    commands = []
    if os.environ.get("WAYLAND_DISPLAY"):
        commands.append(("wl-copy",))
    if os.environ.get("DISPLAY"):
        commands.append(("xclip", "-selection", "clipboard"))
    if sys.platform == "darwin":
        commands.append(("pbcopy",))
    if sys.platform == "win32":
        commands.append(("clip.exe",))
    for command in commands:
        try:
            subprocess.run(
                command, input=sha, text=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=2, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        return "Copied"

    encoded = base64.b64encode(sha.encode("ascii")).decode("ascii")
    sys.stdout.write(f"\x1b]52;c;{encoded}\x07")
    sys.stdout.flush()
    return "Copy requested"


def result_views(rows, styles):
    missing = sum(row.status == MISSING for row in rows)
    release_only = sum(row.status == RELEASE_ONLY for row in rows)
    matched = len({row.source.sha for row in rows if row.source and row.release})
    summary = (
        (f"{missing} missing", styles[MISSING]),
        (f"{matched} matched source", styles["Matched"]),
        (f"{release_only} release only", styles[RELEASE_ONLY]),
    )
    views = (
        rows,
        [row for row in rows if row.status == MISSING],
        [row for row in rows if row.source and row.release],
        [row for row in rows if row.status == RELEASE_ONLY],
    )
    return summary, views


def show_results(screen, repo, source, release, source_ref, release_ref, styles):
    tips = branch_tips(repo, source_ref, release_ref)
    summary, views = result_views(compare(repo, *tips), styles)
    next_refresh = time.monotonic() + REFRESH_INTERVAL
    refresh_error = ""
    view = cursor = 0
    query = ""
    previous_query = None
    clipboard_feedback = ""
    while True:
        if time.monotonic() >= next_refresh:
            next_refresh = time.monotonic() + REFRESH_INTERVAL
            try:
                latest = branch_tips(repo, source_ref, release_ref)
                if latest != tips:
                    previous = search_rows(views[view], query)
                    selected = previous[cursor] if 0 <= cursor < len(previous) else None
                    summary, views = result_views(compare(repo, *latest), styles)
                    tips = latest
                    if selected:
                        available = search_rows(views[view], query)
                        if selected in available:
                            cursor = available.index(selected)
                        else:
                            cursor = next(
                                (index for index, row in enumerate(available)
                                 if (selected.source and row.source == selected.source)
                                 or (selected.release and row.release == selected.release)),
                                cursor,
                            )
                refresh_error = ""
            except GitError as error:
                refresh_error = str(error)
        visible = search_rows(views[view], query)
        height, width = screen.getmaxyx()
        capacity = max(1, height - FIRST_TABLE_ROW - 4)
        cursor = max(0, min(cursor, len(visible) - 1))
        offset = max(0, cursor - capacity + 1)
        screen.erase()
        if height >= MIN_TABLE_HEIGHT and width >= MIN_TABLE_WIDTH:
            if refresh_error:
                put(screen, 0, 1, f"Refresh failed: {refresh_error}", width, styles[MISSING])
            else:
                put(screen, 0, 1, "Cherry-pick tracker", width, styles["Source"])
            x = 1
            for label, style in summary:
                put(screen, 1, x, label, width, style)
                x += len(label) + 3
            view_name = VIEWS[view]
            view_label = f"View: {view_name} ({len(visible)} rows)"
            if previous_query is None and query:
                view_label += f"  Search: {query}"
            put(screen, 2, 1, view_label, width, styles[view_name])
            draw_table(screen, width, source, release, visible[offset:offset + capacity],
                       offset, cursor, styles)
            if previous_query is not None:
                put(screen, height - 2, 1, f"Search: {query}", width)
                put(screen, height - 1, 1, "Enter Apply  Esc Cancel  Ctrl+U Clear", width)
            else:
                put(screen, height - 2, 1, "↑/↓ Scroll  Tab Filter  Enter Details  c/C Copy", width)
                put(screen, height - 1, 1,
                    clipboard_feedback or "/ Search  B Change branches  Q Quit", width)
        else:
            put(screen, 0, 1,
                f"Resize to at least {MIN_TABLE_WIDTH} columns × {MIN_TABLE_HEIGHT} rows", width)
        screen.refresh()

        screen.timeout(max(1, int((next_refresh - time.monotonic()) * 1000)))
        try:
            key = screen.get_wch()
        except curses.error:
            continue
        finally:
            screen.timeout(-1)
        if key != curses.KEY_RESIZE:
            clipboard_feedback = ""
        if previous_query is not None:
            old_query = query
            if key == "\x1b":
                query, previous_query = previous_query, None
            elif key in ("\n", "\r", curses.KEY_ENTER):
                previous_query = None
            elif key == "\x15":
                query = ""
            elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                query = query[:-1]
            elif isinstance(key, str) and key.isprintable():
                query += key
            if query != old_query:
                cursor = 0
            continue
        if key in ("q", "Q", "\x1b"):
            return False
        if key in ("b", "B"):
            return True
        if key == "/":
            previous_query = query
        elif key in ("c", "C") and visible:
            row = visible[cursor]
            commit = (row.release if key == "C" else row.source) or row.source or row.release
            action = copy_hash(commit.sha)
            clipboard_feedback = f"{action}: {commit.sha}"
        elif key == "\t":
            view = (view + 1) % len(views)
            cursor = 0
        elif key == curses.KEY_UP:
            cursor -= 1
        elif key == curses.KEY_DOWN:
            cursor += 1
        elif key == curses.KEY_PPAGE:
            cursor -= capacity
        elif key == curses.KEY_NPAGE:
            cursor += capacity
        elif key in ("\n", "\r", curses.KEY_ENTER) and visible:
            show_details(screen, visible[cursor], styles)


def run(screen, repo, refs, initial_source=None, initial_release=None):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    styles = terminal_styles()
    names = sorted(refs)
    source = initial_source or next(
        (name for name in ("main", "origin/main", "staging") if name in refs), None
    )
    release = initial_release
    while True:
        if initial_source is None:
            source = choose_branch(screen, "Choose source branch (e.g. main or staging)",
                                   [name for name in names if name != initial_release],
                                   styles["Source"], source)
            if source is None:
                return
        if initial_release is None:
            release = choose_branch(screen, "Choose target release branch",
                                    [name for name in names if name != source],
                                    styles["Release"], release)
        initial_source = initial_release = None
        if release is None:
            continue
        screen.erase()
        put(screen, 0, 1, "Comparing branch histories…", screen.getmaxyx()[1])
        screen.refresh()
        if not show_results(screen, repo, source, release, refs[source], refs[release], styles):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git repository path")
    parser.add_argument("-s", "--source", help="Source branch to compare")
    parser.add_argument("-t", "--target", help="Target release branch to compare")
    args = parser.parse_args()
    try:
        refs = branches(args.repo)
        if len(refs) < 2:
            parser.exit(1, "At least two local or remote-tracking branches are required.\n")
        names_by_ref = {ref: name for name, ref in refs.items()}
        source = names_by_ref.get(args.source, args.source)
        target = names_by_ref.get(args.target, args.target)
        for option, name in (("--source", source), ("--target", target)):
            if name is not None and name not in refs:
                parser.error(f"{option}: unknown or ambiguous branch {name!r}. "
                             "Use a branch name from the picker or a full Git ref.")
        if source is not None and source == target:
            parser.error("--source and --target must be different branches")
        if not os.isatty(0) or not os.isatty(1):
            parser.exit(1, "Run the tracker in an interactive terminal.\n")
        curses.wrapper(run, args.repo, refs, source, target)
    except (GitError, curses.error) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130)


if __name__ == "__main__":
    main()
