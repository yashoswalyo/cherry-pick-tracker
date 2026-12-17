# Cherry-pick tracker

A terminal UI for release backports. It pairs original and cherry-picked commits
side by side using the source hash recorded by `git cherry-pick -x`. It also
recognizes hotfixes picked in the reverse direction, from a release back to the
source branch.

![Cherry-pick tracker comparing demo branches side by side with matched, missing, and release-only commits](docs/tui-screenshot.png)

## When to use it

| Use | What it checks | Best for |
| --- | --- | --- |
| `git cherry -v branch_2 branch_1` | Compares patches from `branch_1` with patches in `branch_2`. A `-` marks an equivalent patch and a `+` marks a patch without an equivalent. | Looking for equivalent changes when commits were rebased, applied by email, or cherry-picked without `-x`. |
| `cherry-pick-tracker -s branch_1 -t branch_2` | Follows the recorded `(cherry picked from commit …)` line in either branch’s history and shows the two commit hashes, dates, and status. | Auditing release backports and reverse hotfixes in a workflow that records picks with `-x`. |

For example, a backport can preserve the original change and still have a
different patch ID because the surrounding lines changed. `git cherry` may
report `+` in that case. The tracker can still point to the exact release
commit if its message records the original hash. If the commit has no recorded
reference, an equivalent patch can appear as **Missing** in the tracker. A
recorded match can also remain visible after a revert, so use the diff to
verify the current code when needed.

See the [Git documentation for `git cherry`](https://git-scm.com/docs/git-cherry).

## Download and install

Download the executable for your operating system and architecture from the
[latest GitHub release](https://github.com/yashoswalyo/cherry-pick-tracker/releases/latest).
The executables bundle Python. You still need Git on your `PATH` and an
interactive terminal. Releases contain separate binaries for each platform.

| Platform | Release asset |
| --- | --- |
| Linux x86-64 | `cherry-pick-tracker-linux-x64` |
| Linux ARM64 | `cherry-pick-tracker-linux-arm64` |
| macOS Intel | `cherry-pick-tracker-macos-x64` |
| macOS Apple silicon | `cherry-pick-tracker-macos-arm64` |
| Windows x64 | `cherry-pick-tracker-windows-x64.exe` |

Linux builds use Ubuntu 22.04 runners and require a compatible glibc system.
Windows 11 on ARM can run the x64 executable through
[x64 emulation](https://learn.microsoft.com/en-us/windows/arm/apps-on-arm-x86-emulation).

### Linux and macOS

Run these commands from your download directory, substituting your asset name
as needed.

```sh
mkdir -p "$HOME/.local/bin"
install -m 755 ./cherry-pick-tracker-linux-x64 "$HOME/.local/bin/cherry-pick-tracker"
export PATH="$HOME/.local/bin:$PATH"
cherry-pick-tracker --help
```

Add the `export` line to your shell startup file to use the command in future
terminals.

### Windows

Run these commands in PowerShell from your download directory.

```powershell
$bin = Join-Path $env:LOCALAPPDATA "Programs\cherry-pick-tracker"
New-Item -ItemType Directory -Path $bin -Force | Out-Null
Copy-Item .\cherry-pick-tracker-windows-x64.exe (Join-Path $bin "cherry-pick-tracker.exe")
& (Join-Path $bin "cherry-pick-tracker.exe") --help
```

Add the directory printed by `$bin` to your user `Path` in Windows Environment
Variables, then open a new terminal and run `cherry-pick-tracker --help`.

## Use the tracker

Run inside a Git repository, or pass `--repo /path/to/repo`.

```sh
cherry-pick-tracker -s origin/main -t release/v5.13.0
```

Pass both flags to open the comparison directly. Omit either flag to pick that
branch in the TUI. The branch picker includes local and remote-tracking refs.
The tracker checks the selected refs about once a second and refreshes when
either moves. Remote-tracking refs reflect the latest fetch in your local repo.

| Key | Action |
| --- | --- |
| Arrow keys | Move between rows |
| Tab | Cycle through all, missing, matched, and release-only rows |
| / | Search by full or partial commit hash or message text on either side |
| Enter | Open the selected row’s details, or apply an active search |
| Esc | Cancel an active search |
| Ctrl+U | Clear the query while editing a search |
| c / Shift+C | Copy the full source or release hash. Either key copies the available hash on a one-sided row |
| B / Q | Change branches or quit |

Search ignores case and works within the active view. The table omits shared
history and shows each side’s committer date. Copying uses a desktop clipboard
command where available and otherwise requires a terminal that allows OSC 52
clipboard writes.

## Run from source

Use Python 3.10 or later with `curses`. On Windows, install the
[`windows-curses` package](https://pypi.org/project/windows-curses/) first.

```sh
python3 tracker.py --repo /path/to/repo -s main -t release/v5.13.0
```

## Build a release

Pushing a tag such as `v0.1.0` runs the
[release workflow](.github/workflows/release.yml). It builds each executable on
its target platform with PyInstaller, smoke-tests it with `--help`, and
publishes the five binaries to that tag’s GitHub release once all builds pass.
