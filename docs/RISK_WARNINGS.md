# Risk warnings

**English** · [Русский](RISK_WARNINGS.ru.md)

DiskManager is first of all a monitoring tool. Watching disks is safe: it only reads. Everything on this page is about operations you start yourself.

## Before anything else

- **Back up important data first.** No program can guarantee that a failing disk survives the next operation.
- **A forecast is an estimate.** Some disks die without any SMART warning, and some disks with warnings work for years.
- **Never run the app as root.** It asks for the administrator password when an operation needs it.
- **Check the disk name and serial number** before you confirm. Most disasters are the right operation on the wrong disk.

## What each operation can do

| Operation | Writes to the disk? | Main risk |
|---|---|---|
| Monitoring, SMART self-tests | No | None for the data; a long self-test adds load to a weak disk |
| Surface scan | No | Hours of reading: extra load and heat for a failing disk |
| Speed test | A temporary file | Uses free space while it runs; the file is deleted afterwards |
| Refreshing slow blocks | Yes, the same data | Data in a block can be lost if power fails during the write or the disk is dying |
| Sector repair (remapping) | Yes | The content of an unreadable sector is lost for good |
| File system check | Yes, when it repairs | Damaged files can be cut or moved; copy the disk first |
| Hardware reset | No | Data not yet written from the disk cache can be lost |
| Copying a disk | Yes, to the target | Everything on the target disk is overwritten |
| Erasing a disk | Yes, all of it | Everything is gone, recovery is impossible |

## If the disk is failing

1. Stop writing to it. Do not install, repair or "optimise" anything on it.
2. Copy the data to a healthy disk (**Data recovery → Copy the whole disk**).
3. Run repairs only on the copy, or after the copy is finished.
4. If the disk clicks, disappears or is not detected, switch it off. When the data matters, take it to a data recovery service.

## Privacy

- Logs and reports may contain serial numbers. Remove them before you publish a log.
- AI access is off by default. AI can act only after you grant a permit with your password, and each permit is limited to one disk and a set time. Formatting, erasing and cloning are never available to AI. See [SECURITY.md](../SECURITY.md).

DiskManager comes **without any warranty**, see [LICENSE](../LICENSE).
