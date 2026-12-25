# Running FIS on macOS

Use the same branch on Windows and macOS. The Windows launcher (`Open FIS.cmd`) is the only part of the normal startup process that changes. On a Mac, start FIS from Terminal.

These instructions have been checked against the code. The full test suite passes on macOS with Python 3.12 (verified 25 December 2026).

## First setup

You need Git and Python 3.12 or newer. The GitHub repository is public, so cloning needs no sign-in. FIS uses the Python standard library. No additional Python packages are required.

Open Terminal and check your versions.

```sh
git --version
python3 --version
```

If needed, install [Python for macOS](https://www.python.org/downloads/macos/). To get the current FIS application, clone the development branch.

```sh
git clone --branch fis/form4-importer https://github.com/avison-trading-lab/Financial-Intelligence-System.git
cd Financial-Intelligence-System
python3 -m unittest discover -s tests -v
```

If you already cloned the repository, run `git fetch origin` and `git switch fis/form4-importer` inside it. You can create your own development branch from there.

## Start the dashboard

From the project folder, run this each time you want to open FIS.

```sh
python3 -m fis dashboard --open
```

Keep Terminal open. If the browser does not open automatically, visit [the local dashboard](http://127.0.0.1:8765/terminal). Press **Control+C** in Terminal to stop the server.

A fresh checkout starts with an empty desk. For new filings, open **Form 4 desk → Collection settings** and enter a monitored SEC contact address. For other commands in the [README](README.md), use `python3` in place of `python`.

## Optional transfer from Windows

Git syncs the code. The following data stays on each machine unless you transfer it separately.

### Filings and research

1. Stop FIS on both computers and wait for any imports to finish.
2. Back up any existing Mac `data/` folder. Copy the Windows project’s `data/` folder into the Mac checkout using a private transfer method. Keep the Windows copy until you verify the transfer.
3. Start FIS on the Mac and check the filing counts and **Collection settings**. The copied desk can retain an automatic collection schedule. Keep automatic collection enabled on only one machine if you want to avoid duplicate requests.

The desk uses `data/fis.sqlite3`. Historical research uses `data/history.sqlite3` plus local archives, prices and reports. The folder may also contain your SEC contact in `sec-contact.txt`. Keep it out of Git. Changes to the two copies after transfer are independent.

### Trading journal

The journal lives in browser storage. Copying the database alone leaves the journal behind.

1. In the Windows browser profile you use for FIS, open **Journal → Import & backup → Download backup**.
2. Transfer the JSON file privately to the Mac.
3. In the Mac browser, open **Journal → Import & backup → Restore from a backup** and select the JSON file.

**Restoring replaces all trades, screenshots and notes in the destination journal.** Back up any existing Mac journal first. Use the same browser profile, host and port on subsequent visits to see the restored journal.
