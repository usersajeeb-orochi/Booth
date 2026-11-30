# How updates work

**For you:** Booth checks GitHub for a newer version a few seconds after it starts and then every 12 hours. If there is one, it downloads it in the background. A bar at the top says *Booth X is ready*; press **Restart and update**. Booth closes, swaps in the new files, and opens again, usually in a few seconds. Turn the background check off, or check by hand, in **Settings > Updates**.

**What is safe**
- The download is compared with a SHA-256 checksum published in the release (`manifest.json`) before anything is unpacked. A mismatch deletes it.
- The zip may only contain Booth's program files (`app`, `setup`, `requirements` and the documents). Anything outside that list, any `..` path or link, is rejected.
- Your `data`, `output`, `voices`, `models`, `inbox`, `exports` and the private Python in `runtime` are never replaced.
- Before the swap, the old files are copied to `updates\backup\<old version>`. The new version has 90 seconds to report that it started. If it crashes or stays silent, the old files are restored, the bad version is remembered in `updates\failed.json` and is not downloaded again automatically.
- If an update changes the pinned components (`requirements\*.lock.txt`), they are installed from hash-checked, ready-made packages before Booth starts.
- Nothing is installed or replaced while a render is running; the restart button waits.

**Manual rollback:** `runtime\venv\Scripts\python.exe setup\bootstrap.py rollback`

**Limits**
- Updates need `Start Booth.bat` (or Booth.exe) from version 2.2.0 or later, because those start Booth through `setup\bootstrap.py`. If you installed 2.1.0, download the 2.2.0 zip once and copy its `Start Booth.bat` over yours; after that updates are automatic.
- Booth.exe itself is a small launcher and is not replaced by updates. Download a new one only if a release note says so.
- The GitHub repository must be **public** for other people's copies to see releases. A private repository answers "not found" to anonymous requests.

## For the maintainer: publishing a release
1. Change `VERSION` in `app/config.py` and add a `## <version>` section to `CHANGELOG.md` (it becomes the release notes).
2. Push to `main`.
3. GitHub > Actions > **Release** > *Run workflow*. It builds `Booth.exe` on Windows and publishes `Booth.exe`, `Booth-app.zip`, `Booth-<version>.zip` and `manifest.json` as release `v<version>`. (Pushing a tag `v<version>` runs it too.)

Local check of the release files: `python tools/make_release.py` (writes `dist/`).
