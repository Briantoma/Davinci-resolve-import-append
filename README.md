# Resolve Import & Append

Import a camera card into the day's bin in DaVinci Resolve and append it to the
end of the day's timeline in one step. It's built for DIT and dailies work and
runs from a Finder Quick Action or as a Silverstack post-step, while Resolve
stays open.

It combines two tools:

* **Card import**, modelled on Christy Kail's
  [Resolve Auto Import](https://github.com/ChristyKail/resolve_auto_import):
  one bin per card, all the media inside it imported recursively.
* **Append**, using the code and saved settings of
  [Append It](https://github.com/Briantoma/Davinci-resolve-append-clips): timed
  gaps, reel gaps, reel markers and per-camera clip colours.

DaVinci Resolve **Studio** only, because it uses external scripting. macOS only.
Tested on Resolve Studio 21.2 with the system Python 3.9.

## What it does

Given a card path such as

```
/Volumes/RAID/20261207_Day00/OCF_20261207/A666CU5N
```

1. **Day folder**: it uses the nearest parent folder whose name starts with
   `YYYYMMDD_`, here `20261207_Day00`. Cards with no such parent are skipped.
2. **Date check**: if the folder date is not today, a dialog asks whether to go
   on. Your answer is remembered for that date until 06:00 the next morning, so
   a shoot that runs past midnight only asks once. Cancel stops the run.
3. **Media pool**: the card goes into `Master / 20261207_Day00 / A666CU5N`.
   * The day bin is the one named exactly like the day folder, or else the only
     root bin containing the date. If there is none, it is created.
   * A card whose bin already exists is skipped.
4. **Timeline**: it uses the timeline named exactly like the day folder, or else
   the only timeline containing the date. If there is none, it creates an
   empty one inside the day bin, using the project's timeline settings. If
   several timelines contain the date, that day is not appended.
5. **Append**:
   * Each card goes to the end of the timeline, using the settings last saved
     in Append It (`append_it_settings.json`).
   * WAV files are imported but not appended.
   * There is no gap before the first clip of an empty timeline.
   * Cards selected together are appended in order of their earliest source
     timecode (A001, B001, A002…). If a card has no timecode, all the cards are
     ordered by roll number, then camera letter.
6. **Restore**: the timeline, bin and page you had open are put back
   afterwards. Append It's "jump to Color" setting is ignored.

Every import and append is written to `resolve_import_append.log` next to the
script, and the outcome of each card shows as a macOS notification.

## Install

Run `install.command`. It copies:

```
~/Library/Services/
├── Import and Append to Resolve.workflow
└── resolve_import_append/
    ├── resolve_import_append.py
    └── media_file_extensions.txt
~/Library/Application Support/Pomfort/SilverstackXT9/Scripts/
└── Import_Append_to_Resolve.lua
```

Then turn on **Import and Append to Resolve** in Finder › Quick Actions ›
Customise.

To change the gap, clip order, reels, markers or colours, open
[Append It](https://github.com/Briantoma/Davinci-resolve-append-clips) in Resolve
once, set them there, and close it. This script reads those saved settings on
every run. Without Append It it uses Append It's defaults.

## Use

* **Finder**: with Resolve open, select one or more card folders, right-click,
  then Quick Actions › Import and Append to Resolve.
* **Silverstack**:
  1. In the offload backup action, add a post-step script.
  2. Choose Shared › `Import_Append_to_Resolve.lua`.
  3. Set the working path to the destination path, which is the card folder.
* **Terminal**:
  ```
  python3 resolve_import_append.py /path/to/CARD [/path/to/CARD …]
  ```

To import more file types, add their extensions to `media_file_extensions.txt`.

## Notes

* Resolve is frozen for the whole of each import call, so cards are imported
  in batches of about 8 files (a folder is never split). If an import dies
  half way, the empty card bin it leaves is reused on the next run instead of
  counting as already imported.
* Appends only ever go at the end. If cards finish offloading out of order,
  they land in the order they arrived.
* The Resolve API has no undo grouping, so undoing one append takes several
  ⌘Z presses. The log records exactly what landed where.
* Gaps are made by appending a temporary filler clip and then deleting it, to
  work around a recordFrame bug in Resolve 21. See Append It for details.

## Licence

MIT. The placement code is copied from Append It, which is also MIT.
