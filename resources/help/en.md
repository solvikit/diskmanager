# DiskManager Help

## Quick start

- DiskManager starts with the system and lives in the system tray (next to the clock).
- It watches the disks by itself: it polls them every 5 minutes and tells you if something is wrong.
- Click the tray icon to see the status or open the program window.
- To check a disk right now, press **Full check** on its card.

## What the colors mean

The tray icon shows the worst state among all disks:

- **Green** — all disks are fine. On the disk card: **All good**.
- **Yellow** — there is a warning: open the program and read the reason. On the card: **Needs attention**.
- **Red** — a serious problem: copy your important files as soon as possible. On the card: **The disk may fail**.
- **Black** — the disk does not respond or its connection keeps breaking: check the cable and power first. On the card: **Controller or cable problem**.
- **Gray** — no data for the disk yet: it was just connected or does not report about itself (for example, through some USB adapters). On the card: **No data**.

## Tray icon menu

Right-click the tray icon to open the menu:

![Tray icon menu](images/en/tray_menu.png)

- **Status** — all disks with colored dots (the colors are described above), model and serial number. Each disk has its own submenu: mount check, diagnostics and data copying for that particular disk.
- **Mode: Auto** — shows the current operation mode; a click switches it between automatic and manual.
- **Revoke all AI permissions** — immediately cancels everything you have allowed the AI to do. The item shows the number of active permissions; if there are none, it is inactive.
- **Open the app** — opens the program window.
- **Quit** — closes the program completely; disk monitoring stops.

The other items open the program sections with the same names.

This is how the disk list looks under **Status**:

![Tray icon menu](images/en/tray_status.png)

## Program sections

- **Summary** — a card for each disk: a verdict in plain words, the reason and a button with the right action. **Details** opens the SMART readings, charts and forecast. It also shows mounted partitions: name, file system, used and free space.
- **Check history** — all checks and actions for all disks, with filters. The report of any check can be opened, copied or saved.
- **Diagnostics** — separate checks: self-test, surface, error log, cable and port, fake flash drive check.
- **Maintenance** — freeing unused SSD space (TRIM), power saving and noise, sector repair, firmware, restarting a stuck disk. The **Erase disk…** button fills a disk with zeros before you sell it: the data cannot be brought back.
- **Data recovery** — a copy of a failing disk, search for deleted files, partition recovery, file system check.
- **Speed test** — read and write speed compared with the norm for this type of disk. **Quick speed graph…** shows the speed across the whole disk in about a minute and writes nothing.
- **Settings** — language, appearance, font size, startup, polling frequency, AI access, components.

## Full check

The **Full check** button on the disk card opens the full check. It goes step by step: SMART state, the disk error log, the system log, response time, a short self-test and the forecast. Long steps are selected separately: reading the whole surface, the long self-test, the speed test, the flash drive check.

- You can pause the check, stop it and continue later, even after restarting the program.
- A single step can be run separately with the **Only this** button.
- The computer will not go to sleep by itself during a check.
- At the end you see the result: **The disk is fine**, **There are remarks**, **Copy your important data** or **Check not finished**.
- **Save report** saves the result to a file, and the record stays in **Check history**.
- Speed, latency and IOPS in the report come from one test, named next to them. **SEQ1M** means large blocks in sequence, **RND4K** means small blocks at random, which is always much slower.

## When the program warns you

You get a notification in these cases:

- **The overall state turned yellow or red.** The notification arrives at the moment of the change. While the color stays the same, the program does not repeat it, even if another disk gets a remark. **Summary** always shows the full picture.
- **A disk stopped responding.** The program found disk connection errors in the system log or did not get an answer. The icon turns black and the program window opens.
- **Mechanical wear is growing fast.** A hard disk parked its heads or stopped more than 15 times in 24 hours. It repeats at most once every 6 hours. A gentler mode in **Power saving and noise** usually helps.
- **An AI asks for permission** to run a test or repair (see the section about AI assistants).

To avoid flooding you, the same warning about a disk comes at most once every 5 minutes, and a critical one at most once a minute.

**How to set it up.** Disk state warnings are turned on by **Notify me when something is wrong with a disk** in **Settings**. Controller error notifications and the delivery method are in the same place, behind the **For specialists…** button.

## How errors are counted

The disk keeps its own error counters. Most of them add up over the whole life of the disk and are never reset, so old errors alone are no reason to worry.

**The main rule: growth is the alarm, not the number itself.** The program remembers the counter value by the disk serial number. If it has grown, the warning stays for 7 days after the last growth. If the counter has not moved for 7 days (for example, you replaced the cable), the warning goes away by itself.

- When the program first meets a disk, the current number is taken as the starting point.
- If the serial number is unknown, growth cannot be checked, and any number above zero is treated as a problem.
- Unstable sectors are an exception: they are not accumulated history but a problem right now, so they always raise an alarm.
- Damage to the disk itself (replaced and uncorrectable sectors, media errors) is also an exception: until the program has made sure such a number is not growing, the status is yellow. If it is not growing, the status is green, and at 50 or more a note about old damage is shown. NVMe media errors give yellow at any number.

| Reading | Yellow | Red |
|---|---|---|
| SATA disk temperature | from 45 °C | from 65 °C |
| NVMe temperature | from 70 °C | from 80 °C |
| Replaced sectors, SATA (growing) | from 1 | from 50 |
| Unstable sectors | — | from 1 |
| Uncorrectable read errors (growing) | — | from 1 |
| Transfer errors inside the disk, End-to-End (growing) | — | from 1 |
| The disk did not answer in time (growing) | from 1 | from 10 |
| Cable errors, CRC (growing) | from 1 | never |
| NVMe wear | from 85% | from 98% |
| Wear of other SSDs | from 80% | from 95% |
| NVMe spare memory | near the limit | at or below the limit |
| NVMe integrity errors (growing) | from 1 | — |
| Entry in the disk error log | within the last 24 hours of operation | — |
| Self-test or overall SMART assessment | — | failed |

Cable errors never turn a disk red: almost always the cable or connector is to blame, not the disk itself.

## How the forecast is made

The forecast shows the risk of failure, the expected time left and how confident the estimate is. It is calculated by the program's rules, not by AI.

- Each problem adds points: a reading below the manufacturer's limit — 20, a critical counter that is growing — 15, a less important one — 5. Temperature, wear and hours of operation also count.
- The sum of points gives the level: **Low** — less than 15, **Moderate** — from 15, **High** — from 40, **Critical** — from 70.
- The **Sensitivity** list behind the **For specialists…** button changes how strict it is: on high the limits are 10 points lower, on low they are 10 points higher.
- This is a probability, not a guarantee. A disk can fail without warning, so you always need a backup.

## What to do if a disk may fail

1. **Copy your important files** to another disk or to the cloud. This is the main thing to do.
2. If the disk freezes, clicks or disappears, open **Data recovery** → **Copy the whole disk**: copying starts with the healthy areas.
3. **Do not format or repair the disk** until the data is copied: this speeds up the failure.
4. Do not restart the computer without need: the disk may not start again.
5. If you are not sure, press **Report a problem** in this section and send the file to a specialist.

## How HDD differs from SSD

- **HDD** — a hard disk with spinning platters. Slower, noisy, afraid of shocks, wears mechanically. Cheaper for the same capacity.
- **SSD** — memory with no moving parts. Faster, silent, not afraid of shaking, but it can only be written a limited number of times.
- **NVMe** — the fastest kind of SSD, connected directly to the motherboard.

The program picks checks for the type of disk: for an HDD the surface matters most, for an SSD — the remaining life.

## Why some information is unavailable over USB

Many USB adapters **do not pass** the disk's self-diagnosis data, and the program cannot get it.

- This is not a fault: the disk may be completely healthy.
- Such a disk is usually gray in the list.
- Try another adapter or port, and for an accurate check connect the disk inside the computer.
- Copying files and checking the surface usually work over USB.

## Flash drives and memory cards

Flash drives do not report their own health. This is not a fault.

- Instead of a health verdict the card says **No self-diagnostics**; it also shows the name, label, file system and space.
- **Details** has no temperature, power-on hours, forecast or SMART values: a flash drive has none.
- **Full check** opens the check. **Flash drive check** shows whether the real capacity matches the declared one.
- The system may warn that the flash drive is running out of space. This is normal: the test files are deleted after the check.
- The speed test works for flash drives.
- In **Full check**, the speed test of a flash drive or card only reads it: nothing is written, and it works even if the card is not opened in the file manager. Write speed is measured in the **Speed test** section.
- A **No data** card means the drive is connected but could not be read: the model and size are shown.
- **Erase disk…** in Maintenance fills a flash drive or memory card with zeros. A card has no serial number — instead the wizard asks you to type the disk name (e.g. sdg) from the list on the left.
- If you removed or swapped the card, reopen the wizard: before writing, the program checks that the same media is still in place and refuses if it changed.
- The **Check reader and card** button in Details finds out what is wrong: the reader, the contact or the media itself. The check only reads data and asks for the password.
- Probe answers: "reader not responding" — check the reader, cable and port; "no card or no contact" — insert the card fully; "does not initialize" — reinsert the card or use another reader; "not recognized" — the card does not report its capacity; "media cannot be read" — do not format it, recover the data; "checked areas can be read" — the quick check passed, but only "Full check" looks at the whole card. Progress and the result of each step are shown right in Details.
- If the reader itself is at fault, the probe says so and shows how it replied. "Replies with the wrong number" is a reader fault, not a card fault: the **Work around the reader fault** button turns on reading around it. The reader disconnects for a few seconds and comes back; until a restart, cards in it are read-only. "Goes silent while reading" — change the port or the reader. "Read differently" — copy with **Rescue files**.
- The program recognizes a card by its filesystem mark. If errors were found on it before, a notification and a line on the card appear when it is connected; a new clean check clears the warning, but the error record stays in the history. Formatting changes the mark, so the card may not be recognized; an image-cloned copy keeps the same mark.
- The card also hints "This card has not been checked yet" for a new card and warns "The card or the reader is failing" on read errors or frequent USB port resets in the system log.
- In the card's **Details**, a **Card reader** block shows the reader model and its slots — which one holds a card and which is empty.
- The **Rescue files** button on the card and in **Details** copies files from a sick card: it mounts read-only, each file is read twice and compared. If the reader hangs — pause, unplug it and plug it back; continuing on a different card is refused. «Damaged» means the file read but the reads disagreed; unreadable spots can't be returned — an image is made for them.
- The **Create image** button on the card saves the whole memory card into one file on another disk: choose the disk in the list, nothing on it is erased. Use **Image file…** to pick another folder. If the card is open in the system, the program offers to unmount it. Connected card readers, even empty ones, are listed at the bottom of the summary.
- If not everything was rescued, click **Retry in gentle mode** in the report. It has three options: small chunks (the reader hangs), more rereads (the reads diverged) and keeping the readable part (the file cannot be read). Only damaged and unrescued files are retried.
- The **Extract files from image** button in the rescue report pulls files out of an already-made image: first via filesystem records — names and folders come back, a checkbox adds deleted ones too — and what the filesystem forgot is found by PhotoRec by content. The «by content» method knows neither names nor folders: those files arrive as f0001.jpg. Until the data is rescued, do not use or format the card — new shots overwrite the deleted ones. «Damaged» — the file did not read fully or the decoder found corruption; such files are not deleted.


## Scheduled backups

DiskManager **does not make** scheduled backups. There are proven programs for this:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — simple automatic copying of your files.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — system snapshots to roll back after a bad update.

The **Data recovery** section is for another case: it saves data from a disk that is already failing. Check carefully which disk is chosen as the target: everything on it will be erased.

## Report a problem

1. Press **Report a problem** in this section and choose where to save the ZIP archive.
2. Attach the archive to a problem report on [GitHub](https://github.com/solvikit/diskmanager/issues).
3. It contains only technical information: disk state, check history, forecast and system details. **There are no personal files in it**, and the serial number is hidden, but the disk model is included.

If there are several disks, the archive covers the selected one, or the first in the list if none is selected.

## Simple and expert modes

- **Simple** — recommended for everyone: clear texts and safe actions only.
- **Expert** — technical details and dangerous operations.

**How to turn it on:** **Settings** → **For specialists…** → **Advanced** → **Expert mode** → **Turn on**. You will need to type the phrase `I KNOW WHAT I AM DOING`. The same button turns it off without confirmation.

**What appears:** the **Dependencies and knowledge base** and **MCP server** tabs, file system repair, hardware disk reset and technical descriptions of checks.

The operation mode switch in the icon menu works separately: in **Auto** mode the program only watches, and dangerous actions are available only in **Manual** mode.

## Settings and components

- **Language and font size.** A new language takes effect after the program is restarted.
- **Polling frequency.** From once a minute to once an hour; 5 minutes is usually enough.
- **E-mail alerts…** The program sends an e-mail when a disk starts to fail. E-mails are sent only while it is running.
- **Components.** The bottom of the section shows which programs are missing and what they are for. You can install them with the **Install** button.
- Settings are stored in `~/.config/diskmanager/config.ini`, history in `~/.local/share/diskmanager/`.

## AI assistants: connecting through MCP

You can connect the program to an AI assistant that supports the MCP protocol (for example, Claude, Cursor or Windsurf). It will be able to read disk data, explain it in plain words and, with your permission, run checks. Access is off by default.

**How to connect:**

1. In the program open **Settings** → **AI access** and turn on **Allow AI assistants to use the program**.
2. Add the server to the MCP settings of your AI assistant:

```
{
  "mcpServers": {
    "diskmanager": {
      "command": "/opt/diskmanager/bin/diskmanager-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

3. For Claude Code one command is enough: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Restart the AI assistant and ask: “Which disks are connected?”

**What the AI can read:** the list of disks, SMART readings, the forecast, check history, the disk error log, the change of any reading over time.

**Important about privacy.** The program itself does not send disk data to the internet. But the AI assistant receives disk models, serial numbers and readings, and if it runs in the cloud, this data goes to its owner. If that does not suit you, use a local AI (the section about Ollama).

## Analysis and forecasting with AI

Once the assistant is connected, ask in plain words. Examples:

- “Check the state of all disks and tell me which one to replace first.”
- “Show how the replaced sectors on /dev/sda changed and explain whether the growth is speeding up.”
- “Compare the last surface check with the previous one.”
- “Read the disk error log: is the problem in the disk or in the cable?”
- “Make a six-month forecast from SSD wear and temperature.”
- “Make a plan: what to check today and what in a month.”

**How to get a useful answer:**

- Let the program run for at least a few days: trends are built from the collected history.
- Ask the AI to name the readings and dates behind its conclusion, and compare them with the program.
- An AI forecast is an opinion. It does not change the program's assessment, and the decision to replace a disk is yours.

**Tests and repair at the AI's request.** Three items in **AI access** let the AI ask for actions. All of them are off by default:

- **Tests without writing: self-test, surface check** — the data does not change.
- **File system repair and the badblocks test** — writes to the disk, so make a copy first.
- **Dangerous actions: sector rewriting and disk reset** — some data may be lost.

**How it works:**

1. The AI asks, and a window appears: which disk, what it wants to do, for how long and why.
2. **Allow…** asks for the password, **Change limits** lets you remove what is not needed. Closing the window means refusing.
3. Dangerous actions need a separate check mark and an answer whether there is a copy of the data.
4. When the time is up, the AI cannot start anything new, but what it has started will be finished. **Revoke all AI permissions** stops that too.

On the system disk the AI may only run a self-test. Formatting, erasing and copying disks are never available to the AI.

## Local AI (Ollama)

An experimental feature: a model on your computer explains the forecast in plain words. The data does not go to the network. **The risk is always assessed by the program's rules**, the AI text does not affect it.

1. Install Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Download a model, for example: `ollama pull qwen2.5:3b`
3. Open **Settings** → **For specialists…** and turn on **Enable the LLM layer (explanations and recommendations)**.
4. Press **Check the connection** and choose a model if you wish.

- **Modes:** **Explanations only** or **Explanations + recommendations** (advice is marked separately).
- **Where you see it:** the **AI explanation (experimental)** block in the forecast and a line in the full check report.
- The model receives only technical facts: the type of disk, temperature, problems found. The serial number and file paths are not passed.
- If Ollama is off or slow to answer, the block is simply not shown.
- Small models can make mistakes and know some languages less well.

## Keyboard shortcuts

- **F5** — refresh the disk state.
- **F1** — open help.
- **Ctrl + ,** — open settings.

## Frequent questions

**The program does not see a disk.** Reconnect it. If other programs do not see it either, the problem is in the cable, the port or the disk itself.

**An administrator password is requested.** Some checks need system rights. If you press “Cancel”, the check simply will not start.

**The error count is large, but the disk is green.** That is how it should be if the errors are old and no longer growing. See the section about counters.

**How to close the program completely.** Right-click the tray icon → **Quit**. If you just close the window, monitoring keeps working.

**Can I work from a terminal?** Yes, to read data: `/opt/diskmanager/bin/diskmanager-cli status`. All commands are listed by `--help`.

## For experienced users: Victoria-level techniques

- **Surface check** — reading the whole disk with a delay map. Areas slower than 150 ms are still readable, but with difficulty. The data does not change. The program remembers slow and unreadable places, and the next check's report shows which ones remained, disappeared or appeared.
- **Refresh slow blocks** — a slow block is read and written back with the same data, and the disk itself decides whether to replace the sector with a spare one. Only for an HDD without a USB adapter. The program disconnects the partitions itself and then connects them again. After writing, it reads the blocks once more, and the map shows the new response time. Make a copy first: a power failure during writing will destroy the block.
- **Positioning test** — reads with head jumps. An even 5–15 ms is normal for an HDD, a large spread points to worn mechanics. The data does not change.
- **AAM** — an old “quieter or faster” setting. Disks made after 2010 usually ignore it.
- **HPA and DCO** — a hidden area and a factory capacity setting. View only: removing them can break the partitions.
- **Disk password (ATA Security)** — only the state is shown: a forgotten password locks the disk forever.

**What the program deliberately does not do:** it does not work with controller ports directly, does not change the firmware's service tables and does not turn off heads. That needs laboratory equipment such as PC-3000.
