# MyFitnessPal CLI

CLI for MyFitnessPal diary logging.

This is an unofficial command-line client for searching MyFitnessPal foods and
logging diary entries. It is designed to avoid credential extraction: the
recommended auth mode uses a logged-in browser tab as the credential holder.

## Features

- Search MyFitnessPal foods
- List recent and saved foods from the add-food page
- Log foods from search results, known food IDs, or recent/saved items
- Dry-run every logging command by default
- Use either a LiveTab browser session or caller-supplied cookies
- Parse saved add-food HTML fixtures for offline testing

## Install

```bash
git clone https://github.com/<owner>/myfitnesspal-cli.git
cd myfitnesspal-cli
python3 mfp.py --help
```

The CLI uses only the Python standard library. Tests use `pytest`.

Optional editable install:

```bash
python3 -m pip install -e .
mfp --help
```

## Auth Modes

### LiveTab Session

Use this when you have a logged-in MyFitnessPal tab in Chrome and LiveTab can
see it.

```bash
livetab sessions
python3 mfp.py --session <session-id> auth-check
```

If `livetab` is not on `PATH`, set a command:

```bash
export LIVETAB_CMD='bun /path/to/livetab.js'
python3 mfp.py --session <session-id> auth-check
```

In this mode Chrome keeps cookies internally. The CLI asks the page to make
same-origin MyFitnessPal requests and returns sanitized results. It does not
export browser cookies, bearer tokens, auth headers, `localStorage`, or
`sessionStorage`.

### Cookie Header Or Jar

Use this when you explicitly want browserless HTTP mode.

```bash
export MFP_COOKIE='<cookie-header>'
python3 mfp.py auth-check
```

or:

```bash
export MFP_COOKIE_JAR="$HOME/.config/myfitnesspal/cookies.txt"
python3 mfp.py auth-check
```

`MFP_COOKIE_JAR` must be a Netscape-format `cookies.txt` file.

## Usage

Search foods:

```bash
python3 mfp.py --session <session-id> search banana --meal breakfast --limit 3
```

List recent/saved foods:

```bash
python3 mfp.py --session <session-id> recent --meal breakfast
```

Dry-run logging from search:

```bash
python3 mfp.py --session <session-id> log-search banana --select 1 --meal breakfast --quantity 1
```

Actually log the selected search result:

```bash
python3 mfp.py --session <session-id> log-search banana --select 1 --meal breakfast --quantity 1 --yes
```

Dry-run a recent/saved item:

```bash
python3 mfp.py --session <session-id> log-recent --select 1 --meal breakfast --quantity 1
```

Log a known food ID:

```bash
python3 mfp.py --session <session-id> log-food <food-id> --weight-id <weight-id> --meal breakfast --quantity 1 --yes
```

Meals can be passed as `0` through `5`, or by name:

- `breakfast`
- `morning-snack`
- `lunch`
- `afternoon-snack`
- `dinner`
- `night-snack`

## Safety

Logging commands are dry-run by default. Add `--yes` only when you want to post
to the diary.

Session mode intentionally keeps credentials inside the browser. Cookie mode is
available for users who explicitly provide their own `MFP_COOKIE` or
`MFP_COOKIE_JAR`.

Response summaries redact known token-like page values before printing.

## Offline Fixtures

Use `--page-file` to parse a saved MyFitnessPal add-food page without network
access:

```bash
python3 mfp.py recent --page-file fixtures/add-food-recent.html
python3 mfp.py log-recent --page-file fixtures/add-food-recent.html --select 1 --meal breakfast --quantity 1
python3 mfp.py doctor --page-file fixtures/add-food-recent.html
```

## Development

Run checks:

```bash
python3 -m py_compile mfp.py tests/test_parsers.py
pytest -q
python3 mfp.py doctor --page-file fixtures/add-food-recent.html
```

## Notes

This project depends on MyFitnessPal's web UI and private endpoints, which can
change without notice. Treat it as a personal automation tool, not a stable API
client.

This project is not affiliated with or endorsed by MyFitnessPal.

## License

MIT
