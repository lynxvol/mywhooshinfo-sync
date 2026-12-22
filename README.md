# MyWhooshInfo Sync for Gemini Cycling Coach

Automatically collects **MyWhoosh routes (with full gradient & climb profiles)**, **weekly world schedules**, and **active/upcoming missions** from [mywhooshinfo.com](https://mywhooshinfo.com/) via GitHub Actions and syncs them into a **dedicated Google Sheet** (`MyWhoosh Routes & Missions`) for your Gemini Coaching Skill.

## Architecture

```text
mywhooshinfo.com (public HTML + embedded Highcharts/map JSON)
       │
       ▼  GitHub Actions (daily missions/schedule + weekly full route profiles)
GitHub Repo (data/missions.json, data/mission_events_7d.csv, data/routes.csv, data/world_schedule.csv)
       │
       ▼  Google Apps Script (apps_script/SyncMyWhooshSheet.gs)
Google Sheet: "MyWhoosh Routes & Missions"
  ├── Coach_Summary      (compact digest for Gemini)
  ├── Missions           (active/upcoming missions + 7-day slot summary + User_Intent / My_Progress)
  ├── Mission_Events_7d  (exact 7-day mission dates & times from MyWhooshInfo Future Events)
  ├── Routes             (124+ routes with gradient breakdown, climbs, & W/kg durations)
  └── World_Schedule     (Mon–Sun open worlds)
       │
       ▼  Attached alongside "Intervals.icu Training Log"
Gemini App Coaching Skill
```

## Quick Setup (5 Minutes)

### 1. Push This Repo to GitHub
Create a GitHub repository (public is easiest; private also works with a read-only token) and push this folder:
```bash
git init
git add .
git commit -m "Initial MyWhooshInfo sync setup"
git branch -M main
git remote add origin https://github.com/lynxvol/mywhooshinfo-sync.git
git push -u origin main
```
Go to **Actions** in your GitHub repo and run **Sync MyWhooshInfo Data** once manually (`mode: all`) to confirm permissions (`Settings -> Actions -> General -> Workflow permissions -> Read and write permissions`).

### 2. Create the Dedicated Google Sheet
1. Create a new Google Sheet named **`MyWhoosh Routes & Missions`**.
2. Open **Extensions -> Apps Script**.
3. Replace the default code with `apps_script/SyncMyWhooshSheet.gs`.
4. Update `GITHUB_OWNER` and `GITHUB_REPO` in `CONFIG` at the top of the file.
   - *(If your repo is private: go to Apps Script **Project Settings -> Script Properties** and add `GITHUB_TOKEN` with a fine-grained read-only PAT for this repo.)*
5. Save, reload the Google Sheet, and run **MyWhoosh Sync -> Sync All Now**.
6. Click **MyWhoosh Sync -> Install Daily Auto-Sync Trigger (08:30)** to automate daily refreshes.

### 3. Update Your Gemini Coaching Skill
1. Open your Gemini Coaching Skill in the Gemini app.
2. Attach **`MyWhoosh Routes & Missions`** from Google Drive (keeping it separate from `Intervals.icu Training Log`).
3. Append the instructions from `docs/gemini_skill_update.md` into your skill prompt.

## Running Locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Fast daily sync (missions + world schedule)
python scraper.py --mode daily --tz-offset 8

# Full sync (missions + world schedule + all route profiles)
python scraper.py --mode all --tz-offset 8
```
