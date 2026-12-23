//! Finds files by name on whole drives in milliseconds, and text in them, for autocua_mcp/files.py.
//!
//! Each fixed NTFS drive has its folder tree in memory, and saved on the disk for the next start. What keeps it right is
//! the drive's change journal: it can be read without administrator rights, and then says only in which folder something
//! changed. Those folders are listed again, before each search and every few seconds, and nothing else is.
//! When the journal no longer reaches back to where the index stopped, the drive is walked anew, and the old index
//! answers meanwhile. A folder on any other drive is walked when it is asked for, with the same code.

use std::cmp::Ordering as Order;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::ffi::c_void;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufReader, Read, Write};
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::AsRawHandle;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, RwLock, RwLockReadGuard, RwLockWriteGuard};
use std::time::{Duration, Instant};

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use regex::bytes::{Regex, RegexBuilder};
use serde_json::{json, Value};

#[link(name = "kernel32")]
extern "system" {
    fn GetFileInformationByHandleEx(file: *mut c_void, class: i32, buffer: *mut c_void, size: u32) -> i32;
    fn DeviceIoControl(
        file: *mut c_void, code: u32, input: *const c_void, input_size: u32, output: *mut c_void, output_size: u32,
        returned: *mut u32, overlapped: *mut c_void,
    ) -> i32;
    fn GetLogicalDrives() -> u32;
    fn GetDriveTypeW(root: *const u16) -> u32;
    fn GetVolumeInformationW(
        root: *const u16, name: *mut u16, name_size: u32, serial: *mut u32, longest: *mut u32, flags: *mut u32,
        system: *mut u16, system_size: u32,
    ) -> i32;
}

const BACKUP_SEMANTICS: u32 = 0x0200_0000; // what opens a folder
const NTFS_ROOT: u64 = 0x0005_0000_0000_0005;
const THREADS: usize = 8;
const REFRESH: Duration = Duration::from_secs(5);
/// The index is saved again when the journal has moved on by this much. Journals are 32 MB by default.
const SAVE_EVERY: i64 = 8 << 20;
const MAGIC: &[u8; 8] = b"ACFILES1";
/// At the top of a drive: what is deleted already, and what nobody may read.
const NOT_INDEXED: [&str; 2] = ["$recycle.bin", "system volume information"];
/// Programs' own files: they come after the user's in the "best" order.
const NOISE: [&str; 14] = [
    "windows", "program files", "program files (x86)", "programdata", "appdata", "node_modules", ".git", "__pycache__",
    "site-packages", ".cache", ".cargo", ".venv", "venv", "target",
];
/// Folders that a search for text leaves out, unless it starts in one.
const NO_TEXT: [&str; 12] = [
    "node_modules", ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "target", "dist", ".next", ".cache", ".mypy_cache",
];

fn lock<T>(of: &Mutex<T>) -> MutexGuard<'_, T> {
    of.lock().unwrap_or_else(|e| e.into_inner())
}
fn reading<T>(of: &RwLock<T>) -> RwLockReadGuard<'_, T> {
    of.read().unwrap_or_else(|e| e.into_inner())
}
fn writing<T>(of: &RwLock<T>) -> RwLockWriteGuard<'_, T> {
    of.write().unwrap_or_else(|e| e.into_inner())
}
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

// ---- one folder's list

#[derive(Clone, Copy)]
struct Fact {
    size: u64,
    changed: u32, // seconds since 1970
}

#[derive(Default)]
struct Listing {
    names: Vec<u8>, // each file's name with a 0 after it
    facts: Vec<Fact>,
    folders: Vec<Folder>,
}

struct Folder {
    name: String,
    id: u64,
    changed: u32,
    enter: bool, // false for a link to another folder
}

fn open_folder(path: &str, access: u32) -> io::Result<File> {
    OpenOptions::new().access_mode(access).share_mode(7).custom_flags(BACKUP_SEMANTICS).open(format!("{path}\\"))
}

fn number<const N: usize>(from: &[u8], at: usize) -> [u8; N] {
    from[at..at + N].try_into().unwrap()
}

/// `path` starts with \\?\ and has no \ at its end. `buffer` is u64s for their alignment.
fn list(path: &str, buffer: &mut [u64]) -> io::Result<Listing> {
    let folder = open_folder(path, 1)?;
    let mut found = Listing::default();
    // FileIdBothDirectoryInfo has the folders' ids. Not every file system knows it: then FileFullDirectoryInfo.
    let (mut class, mut name_at) = (10, 104);
    let mut first = true;
    loop {
        let size = std::mem::size_of_val(buffer);
        let done = unsafe { GetFileInformationByHandleEx(folder.as_raw_handle(), class, buffer.as_mut_ptr().cast(), size as u32) };
        if done == 0 {
            let error = io::Error::last_os_error();
            match error.raw_os_error() {
                Some(18) => return Ok(found), // no more files
                Some(2) if first => return Ok(found),
                Some(1 | 50 | 87 | 124) if first && class == 10 => {
                    (class, name_at) = (14, 68);
                    continue;
                }
                _ => return Err(error),
            }
        }
        first = false;
        let bytes = unsafe { std::slice::from_raw_parts(buffer.as_ptr().cast::<u8>(), size) };
        let mut at = 0;
        loop {
            let entry = &bytes[at..];
            let next = u32::from_le_bytes(number(entry, 0)) as usize;
            let attributes = u32::from_le_bytes(number(entry, 56));
            let length = u32::from_le_bytes(number(entry, 60)) as usize;
            let units: Vec<u16> =
                entry[name_at..name_at + length].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
            let name = String::from_utf16_lossy(&units);
            let changed = (i64::from_le_bytes(number(entry, 24)) / 10_000_000 - 11_644_473_600).clamp(0, u32::MAX as i64) as u32;
            if attributes & 0x10 == 0 {
                found.names.extend_from_slice(name.as_bytes());
                found.names.push(0);
                found.facts.push(Fact { size: u64::from_le_bytes(number(entry, 40)), changed });
            } else if name != "." && name != ".." {
                // Of a reparse point this has the tag. Links and mount points have the "name surrogate" bit, OneDrive's
                // folders do not.
                let tag = u32::from_le_bytes(number(entry, 64));
                let id = if class == 10 { u64::from_le_bytes(number(entry, 96)) } else { 0 };
                found.folders.push(Folder { name, id, changed, enter: attributes & 0x400 == 0 || tag & 0x2000_0000 == 0 });
            }
            if next == 0 {
                break;
            }
            at += next;
        }
    }
}

// ---- the tree

struct Dir {
    name: Box<str>,
    parent: u32,
    id: u64,
    changed: u32,
    live: bool,
    names: Box<[u8]>,
    facts: Box<[Fact]>,
    folders: Vec<u32>,
}

struct Tree {
    top: String, // "C:", or the folder walked, without \\?\ and without \ at the end
    dirs: Vec<Dir>, // 0 is the top
    by_id: Option<HashMap<u64, u32>>, // None where ids mean nothing
    free: Vec<u32>,
    files: usize,
}

struct Job {
    at: u32,
    id: u64,
    path: String,
}

fn verbatim(path: &str) -> String {
    match path.strip_prefix("\\\\") {
        Some(share) => format!("\\\\?\\UNC\\{share}"),
        None => format!("\\\\?\\{path}"),
    }
}

impl Tree {
    fn new(top: String, ids: bool) -> Tree {
        let id = if ids { NTFS_ROOT } else { 0 };
        let root = Dir {
            name: "".into(), parent: 0, id, changed: 0, live: true, names: Box::default(), facts: Box::default(), folders: Vec::new(),
        };
        Tree { top, dirs: vec![root], by_id: ids.then(|| HashMap::from([(id, 0)])), free: Vec::new(), files: 0 }
    }

    fn folders(&self) -> usize {
        self.dirs.len() - self.free.len() - 1
    }

    /// None for one that hangs on nothing, which a move seen halfway can leave until the next refresh.
    fn path(&self, mut at: u32) -> Option<String> {
        let mut parts = Vec::new();
        while at != 0 {
            let dir = &self.dirs[at as usize];
            if !dir.live || parts.len() > 2000 {
                return None;
            }
            parts.push(&*dir.name);
            at = dir.parent;
        }
        let mut path = self.top.clone();
        for part in parts.iter().rev() {
            path.push('\\');
            path.push_str(part);
        }
        Some(path)
    }

    fn job(&self, at: u32) -> Option<Job> {
        Some(Job { at, id: self.dirs[at as usize].id, path: verbatim(&self.path(at)?) })
    }

    fn find(&self, below_top: &str) -> Option<u32> {
        let mut at = 0u32;
        for part in below_top.split('\\').filter(|p| !p.is_empty()) {
            let folders = &self.dirs[at as usize].folders;
            let exact = folders.iter().find(|&&c| &*self.dirs[c as usize].name == part);
            at = *exact.or_else(|| {
                let small = part.to_lowercase();
                folders.iter().find(|&&c| self.dirs[c as usize].name.to_lowercase() == small)
            })?;
        }
        Some(at)
    }

    /// Takes in a folder's new list. Gives the folders in it that are to be listed too; those that are gone go to `gone`
    /// with it, and stay until all is taken in: they may have moved to a folder that comes later.
    fn take(&mut self, job: &Job, listing: Listing, gone: &mut Vec<(u32, u32)>) -> Vec<Job> {
        let at = job.at;
        let dir = &mut self.dirs[at as usize];
        if !dir.live || dir.id != job.id {
            return Vec::new();
        }
        self.files = self.files + listing.facts.len() - dir.facts.len();
        dir.names = listing.names.into_boxed_slice();
        dir.facts = listing.facts.into_boxed_slice();
        let before = std::mem::take(&mut dir.folders);
        let mut now = Vec::with_capacity(listing.folders.len());
        let mut more = Vec::new();
        for folder in listing.folders {
            if at == 0 && self.by_id.is_some() && NOT_INDEXED.contains(&folder.name.to_lowercase().as_str()) {
                continue;
            }
            let known = self.by_id.as_ref().and_then(|ids| ids.get(&folder.id).copied());
            if let Some(child) = known {
                if child == 0 || self.is_in(at, child) {
                    continue;
                }
                let parent = self.dirs[child as usize].parent;
                if parent != at {
                    self.dirs[parent as usize].folders.retain(|&c| c != child);
                }
                let dir = &mut self.dirs[child as usize];
                dir.parent = at;
                dir.changed = folder.changed;
                if *dir.name != *folder.name {
                    dir.name = folder.name.into();
                }
                now.push(child);
                continue;
            }
            let path = format!("{}\\{}", job.path, folder.name);
            let dir = Dir {
                name: folder.name.into(), parent: at, id: folder.id, changed: folder.changed, live: true,
                names: Box::default(), facts: Box::default(), folders: Vec::new(),
            };
            let child = match self.free.pop() {
                Some(slot) => {
                    self.dirs[slot as usize] = dir;
                    slot
                }
                None => {
                    self.dirs.push(dir);
                    self.dirs.len() as u32 - 1
                }
            };
            if let Some(ids) = &mut self.by_id {
                ids.insert(folder.id, child);
            }
            now.push(child);
            if folder.enter {
                more.push(Job { at: child, id: folder.id, path });
            }
        }
        if !before.is_empty() {
            let kept: HashSet<u32> = now.iter().copied().collect();
            gone.extend(before.into_iter().filter(|c| !kept.contains(c)).map(|c| (c, at)));
        }
        self.dirs[at as usize].folders = now;
        more
    }

    fn is_in(&self, mut at: u32, folder: u32) -> bool {
        for _ in 0..2000 {
            if at == folder {
                return true;
            }
            if at == 0 {
                return false;
            }
            at = self.dirs[at as usize].parent;
        }
        true
    }

    fn drop_gone(&mut self, gone: Vec<(u32, u32)>) {
        for (child, parent) in gone {
            let dir = &self.dirs[child as usize];
            if !dir.live || dir.parent != parent || self.dirs[parent as usize].folders.contains(&child) {
                continue;
            }
            let mut rest = vec![child];
            while let Some(at) = rest.pop() {
                let dir = &mut self.dirs[at as usize];
                if !dir.live {
                    continue;
                }
                dir.live = false;
                self.files -= dir.facts.len();
                dir.names = Box::default();
                dir.facts = Box::default();
                rest.append(&mut dir.folders);
                if let Some(ids) = &mut self.by_id {
                    if ids.get(&dir.id) == Some(&at) {
                        ids.remove(&dir.id);
                    }
                }
                self.free.push(at);
            }
        }
    }

    // -- on the disk

    /// What is saved, made in memory: the disk can take seconds, and changes must not wait for it.
    fn bytes(&self, journal: &Journal) -> io::Result<Vec<u8>> {
        let mut out = Vec::with_capacity(self.files * 40 + self.dirs.len() * 60);
        out.write_all(MAGIC)?;
        out.write_all(&journal.id.to_le_bytes())?;
        out.write_all(&journal.next.to_le_bytes())?;
        let mut order = vec![(0u32, 0u32)]; // each folder after the one it is in, with that one's place in the file
        let mut n = 0;
        while n < order.len() {
            let dir = &self.dirs[order[n].0 as usize];
            order.extend(dir.folders.iter().map(|&c| (c, n as u32)));
            n += 1;
        }
        out.write_all(&(order.len() as u32).to_le_bytes())?;
        for (at, parent) in order {
            let dir = &self.dirs[at as usize];
            out.write_all(&parent.to_le_bytes())?;
            out.write_all(&dir.id.to_le_bytes())?;
            out.write_all(&dir.changed.to_le_bytes())?;
            for (size, bytes) in [(dir.name.len(), dir.name.as_bytes()), (dir.names.len(), &*dir.names)] {
                out.write_all(&(size as u32).to_le_bytes())?;
                out.write_all(bytes)?;
            }
            out.write_all(&(dir.facts.len() as u32).to_le_bytes())?;
            for fact in &dir.facts {
                out.write_all(&fact.size.to_le_bytes())?;
                out.write_all(&fact.changed.to_le_bytes())?;
            }
        }
        out.write_all(MAGIC)?; // written to its end
        Ok(out)
    }

    fn load(file: &Path, top: &str) -> io::Result<(Tree, Journal)> {
        fn take<const N: usize>(from: &mut impl Read) -> io::Result<[u8; N]> {
            let mut bytes = [0; N];
            from.read_exact(&mut bytes)?;
            Ok(bytes)
        }
        fn block(from: &mut impl Read, most: u64) -> io::Result<Vec<u8>> {
            let size = u32::from_le_bytes(take(from)?) as u64;
            if size > most {
                return Err(io::ErrorKind::InvalidData.into());
            }
            let mut bytes = vec![0; size as usize];
            from.read_exact(&mut bytes)?;
            Ok(bytes)
        }
        let bad = || io::Error::from(io::ErrorKind::InvalidData);
        let whole = fs::metadata(file)?.len();
        let mut from = BufReader::with_capacity(1 << 20, File::open(file)?);
        if &take::<8>(&mut from)? != MAGIC {
            return Err(bad());
        }
        let journal = Journal { id: u64::from_le_bytes(take(&mut from)?), next: i64::from_le_bytes(take(&mut from)?) };
        let count = u32::from_le_bytes(take(&mut from)?);
        if count == 0 || count as u64 > whole / 28 {
            return Err(bad());
        }
        let mut tree = Tree::new(top.to_string(), true);
        let mut ids = HashMap::with_capacity(count as usize);
        tree.dirs = Vec::with_capacity(count as usize);
        for at in 0..count {
            let parent = u32::from_le_bytes(take(&mut from)?);
            let id = u64::from_le_bytes(take(&mut from)?);
            let changed = u32::from_le_bytes(take(&mut from)?);
            let name = String::from_utf8(block(&mut from, whole)?).map_err(|_| bad())?;
            let names = block(&mut from, whole)?;
            let facts = u32::from_le_bytes(take(&mut from)?) as usize;
            if (at > 0 && parent >= at) || names.iter().filter(|&&b| b == 0).count() != facts {
                return Err(bad());
            }
            let mut told = vec![0; facts * 12];
            from.read_exact(&mut told)?;
            let facts: Box<[Fact]> = told
                .chunks_exact(12)
                .map(|c| Fact { size: u64::from_le_bytes(number(c, 0)), changed: u32::from_le_bytes(number(c, 8)) })
                .collect();
            tree.files += facts.len();
            tree.dirs.push(Dir {
                name: name.into(), parent, id, changed, live: true, names: names.into(), facts, folders: Vec::new(),
            });
            if at > 0 {
                tree.dirs[parent as usize].folders.push(at);
            }
            ids.insert(id, at);
        }
        if &take::<8>(&mut from)? != MAGIC {
            return Err(bad());
        }
        tree.by_id = Some(ids);
        Ok((tree, journal))
    }
}

fn save(file: &Path, bytes: &[u8]) -> io::Result<()> {
    let part = file.with_extension(format!("{}.part", std::process::id()));
    let done = File::create(&part).and_then(|mut out| {
        out.write_all(bytes)?;
        out.sync_all()
    });
    done.and_then(|_| fs::rename(&part, file)).inspect_err(|_| {
        let _ = fs::remove_file(&part);
    })
}

/// Lists `jobs`' folders, and all in them that the tree does not know yet. False when `until` came first.
fn walk(tree: &RwLock<Tree>, jobs: Vec<Job>, until: Option<Instant>, mut meanwhile: impl FnMut()) -> bool {
    // By their place in the drive's file table, and taken upwards from the last one taken, then from the start again:
    // a hard disk's head would otherwise jump for each folder.
    type Order = (u64, u32);
    fn sorted(jobs: Vec<Job>) -> impl Iterator<Item = (Order, Job)> {
        jobs.into_iter().map(|j| ((j.id & 0xffff_ffff_ffff, j.at), j))
    }
    struct Queue {
        jobs: BTreeMap<Order, Job>,
        head: Order,
        busy: usize,
        late: bool,
    }
    if jobs.is_empty() {
        return true;
    }
    let queue = Mutex::new(Queue { jobs: sorted(jobs).collect(), head: (0, 0), busy: 0, late: false });
    let turn = Condvar::new();
    let gone = Mutex::new(Vec::new());
    std::thread::scope(|scope| {
        for _ in 0..THREADS {
            scope.spawn(|| {
                let mut buffer = vec![0u64; 16 << 10];
                let mut mine = lock(&queue);
                loop {
                    if mine.late || (mine.jobs.is_empty() && mine.busy == 0) {
                        turn.notify_all();
                        return;
                    }
                    if mine.jobs.is_empty() {
                        mine = turn.wait(mine).unwrap_or_else(|e| e.into_inner());
                        continue;
                    }
                    let share = (mine.jobs.len() / THREADS).clamp(1, 16);
                    let mut taken = Vec::with_capacity(share);
                    while taken.len() < share {
                        let head = mine.head;
                        let next = mine.jobs.range(head..).next().map(|(k, _)| *k);
                        let Some(next) = next.or_else(|| mine.jobs.keys().next().copied()) else { break };
                        mine.head = next;
                        taken.extend(mine.jobs.remove(&next));
                    }
                    mine.busy += 1;
                    drop(mine);
                    // One that cannot be read keeps what is known of it: when it is gone, the folder it was in says so.
                    let lists: Vec<_> = taken.iter().filter_map(|job| Some((job, list(&job.path, &mut buffer).ok()?))).collect();
                    let mut more = Vec::new();
                    {
                        let mut left = Vec::new();
                        let mut tree = writing(tree);
                        for (job, listing) in lists {
                            more.append(&mut tree.take(job, listing, &mut left));
                        }
                        drop(tree);
                        lock(&gone).append(&mut left);
                    }
                    mine = lock(&queue);
                    mine.busy -= 1;
                    mine.jobs.extend(sorted(more));
                    turn.notify_all();
                }
            });
        }
        let mut now = lock(&queue);
        while !(now.jobs.is_empty() && now.busy == 0) {
            now = turn.wait_timeout(now, Duration::from_millis(300)).unwrap_or_else(|e| e.into_inner()).0;
            if until.is_some_and(|t| Instant::now() > t) {
                now.late = true;
                turn.notify_all();
                break;
            }
            drop(now);
            meanwhile();
            now = lock(&queue);
        }
    });
    writing(tree).drop_gone(gone.into_inner().unwrap_or_else(|e| e.into_inner()));
    !queue.into_inner().unwrap_or_else(|e| e.into_inner()).late
}

// ---- the change journal

#[derive(Clone, Copy)]
struct Journal {
    id: u64,
    next: i64,
}

fn control(file: &File, code: u32, input: &[u8], output: &mut [u8]) -> io::Result<usize> {
    let mut size = 0;
    let done = unsafe {
        DeviceIoControl(
            file.as_raw_handle(), code, input.as_ptr().cast(), input.len() as u32, output.as_mut_ptr().cast(),
            output.len() as u32, &mut size, std::ptr::null_mut(),
        )
    };
    if done == 0 { Err(io::Error::last_os_error()) } else { Ok(size as usize) }
}

impl Journal {
    fn now(drive: &File) -> io::Result<Journal> {
        let mut told = [0u8; 80];
        control(drive, 0x0009_00f4, &[], &mut told)?; // FSCTL_QUERY_USN_JOURNAL
        Ok(Journal { id: u64::from_le_bytes(number(&told, 0)), next: i64::from_le_bytes(number(&told, 16)) })
    }

    /// Adds the ids of the folders in which something changed since. An error when the journal does not say.
    fn read(&mut self, drive: &File, changed: &mut HashSet<u64>) -> io::Result<()> {
        // Files made, removed, renamed, linked, written to, given another date, or made a link.
        const REASONS: u32 = 0x1 | 0x2 | 0x4 | 0x100 | 0x200 | 0x1000 | 0x2000 | 0x8000 | 0x1_0000 | 0x10_0000;
        let mut told = vec![0u8; 256 << 10];
        loop {
            let mut ask = Vec::with_capacity(48);
            ask.extend(self.next.to_le_bytes());
            ask.extend(REASONS.to_le_bytes());
            ask.extend([0; 4 + 8 + 8]); // not only at close; do not wait
            ask.extend(self.id.to_le_bytes());
            ask.extend([2, 0, 2, 0, 0, 0, 0, 0]); // records of version 2
            let size = control(drive, 0x0009_03ab, &ask, &mut told)?; // FSCTL_READ_UNPRIVILEGED_USN_JOURNAL
            let next = i64::from_le_bytes(number(&told, 0));
            let mut at = 8;
            while at + 60 <= size {
                changed.insert(u64::from_le_bytes(number(&told, at + 16)));
                at += (u32::from_le_bytes(number(&told, at)) as usize).max(60);
            }
            if size <= 8 || next == self.next {
                self.next = next;
                return Ok(());
            }
            self.next = next;
        }
    }
}

// ---- a drive

struct Volume {
    top: String,
    file: PathBuf,
    tree: RwLock<Tree>,
    ready: AtomicBool,    // the tree has the whole drive
    walking: AtomicBool,
    again: AtomicBool,
    turns: Mutex<(u64, u64)>, // refreshes asked for, and done
    turn: Condvar,
    trouble: Mutex<Option<String>>,
    saving: AtomicBool,
    unsaved: Mutex<Option<String>>, // why, when the last save failed
}

impl Volume {
    fn refresh(&self, wait: Duration) -> bool {
        let mut turns = lock(&self.turns);
        turns.0 += 1;
        let mine = turns.0;
        self.turn.notify_all();
        let (turns, _) = self.turn.wait_timeout_while(turns, wait, |t| t.1 < mine).unwrap_or_else(|e| e.into_inner());
        turns.1 >= mine
    }

    /// The drive's own thread: nothing else changes its tree.
    fn keep(self: Arc<Self>) {
        let mut saved = None;
        if let Ok((tree, journal)) = Tree::load(&self.file, &self.top) {
            *writing(&self.tree) = tree;
            self.ready.store(true, Relaxed);
            saved = Some(journal);
        }
        let mut journal = saved;
        loop {
            let asked = lock(&self.turns).0;
            let done = self.update(&mut journal);
            *lock(&self.trouble) = done.err().map(|e| e.to_string());
            {
                let mut turns = lock(&self.turns);
                turns.1 = asked;
                self.turn.notify_all();
            }
            if let Some(now) = journal {
                let due = saved.is_none_or(|s| s.id != now.id || now.next - s.next > SAVE_EVERY);
                if due && self.ready.load(Relaxed) && !self.saving.swap(true, Relaxed) {
                    let bytes = reading(&self.tree).bytes(&now);
                    let own = self.clone();
                    std::thread::spawn(move || {
                        let done = bytes.and_then(|b| save(&own.file, &b));
                        *lock(&own.unsaved) = done.err().map(|e| format!("the index could not be saved: {e}"));
                        own.saving.store(false, Relaxed);
                    });
                    saved = Some(now); // after a failure too: not again at once
                }
            }
            let turns = lock(&self.turns);
            drop(self.turn.wait_timeout_while(turns, REFRESH, |t| t.0 == asked).unwrap_or_else(|e| e.into_inner()));
        }
    }

    fn update(&self, journal: &mut Option<Journal>) -> io::Result<()> {
        let drive = open_folder(&verbatim(&self.top), 0)?;
        let mut changed = HashSet::new();
        let rebuild = self.again.swap(false, Relaxed);
        if let Some(from) = journal.as_mut().filter(|_| !rebuild) {
            if from.read(&drive, &mut changed).is_ok() {
                self.list_again(&changed);
                return Ok(());
            }
            changed.clear(); // it does not reach back that far, or was made anew
        }
        let mut from = Journal::now(&drive)?;
        self.walking.store(true, Relaxed);
        let fresh = RwLock::new(Tree::new(self.top.clone(), true));
        // The first time what was found so far can be searched meanwhile.
        let first = !self.ready.load(Relaxed);
        if first {
            *writing(&self.tree) = Tree::new(self.top.clone(), true);
        }
        let tree = if first { &self.tree } else { &fresh };
        let start = reading(tree).job(0).into_iter().collect();
        let mut lost = Ok(());
        walk(tree, start, None, || {
            if lost.is_ok() {
                lost = from.read(&drive, &mut changed);
            }
        });
        self.walking.store(false, Relaxed);
        if reading(tree).dirs.len() < 2 && reading(tree).files == 0 {
            return Err(io::Error::other("nothing on the drive could be read"));
        }
        if !first {
            let whole = fresh.into_inner().unwrap_or_else(|e| e.into_inner());
            *writing(&self.tree) = whole;
        }
        if lost.is_ok() {
            lost = from.read(&drive, &mut changed);
        }
        self.list_again(&changed);
        self.ready.store(true, Relaxed);
        if lost.is_err() {
            from = Journal::now(&drive)?;
        }
        *journal = Some(from);
        lost
    }

    fn list_again(&self, changed: &HashSet<u64>) {
        let jobs = {
            let tree = reading(&self.tree);
            let known = |id| tree.by_id.as_ref()?.get(id).copied();
            changed.iter().filter_map(|id| tree.job(known(id)?)).collect()
        };
        walk(&self.tree, jobs, None, || ());
    }
}

/// The letters of the drives that can be indexed.
fn ntfs_drives() -> Vec<String> {
    let there = unsafe { GetLogicalDrives() };
    let fixed_ntfs = |top: &String| {
        let root = wide(&format!("{top}\\"));
        let mut system = [0u16; 32];
        let none = std::ptr::null_mut();
        let known = unsafe {
            GetDriveTypeW(root.as_ptr()) == 3
                && GetVolumeInformationW(root.as_ptr(), none, 0, none.cast(), none.cast(), none.cast(), system.as_mut_ptr(), 32) != 0
        };
        known && String::from_utf16_lossy(&system).trim_end_matches('\0') == "NTFS"
    };
    (0..26u8).filter(|n| there >> n & 1 == 1).map(|n| format!("{}:", (b'A' + n) as char)).filter(fixed_ntfs).collect()
}

// ---- what is looked for

enum On {
    Name,
    Path,
}

struct Test {
    regex: Regex,
    on: On,
    not: bool,
}

#[derive(Default)]
struct Wanted {
    tests: Vec<Test>,
    any: Vec<Regex>,       // at least one of these, when there are some
    quick: Option<Regex>,  // text that is in each name wanted: it is looked for in a folder's names at once
    plain: String,         // for the order
    files: bool,
    folders: bool,
    size: (u64, u64),
    changed: (u32, u32),
}

fn regex(pattern: &str) -> PyResult<Regex> {
    RegexBuilder::new(pattern).case_insensitive(true).build().map_err(|e| PyValueError::new_err(format!("invalid pattern: {e}")))
}

/// `*` and `?` as a regex for a whole name, or for the end of a path; there `*` stays in a folder and `**` does not.
fn glob(pattern: &str, path: bool) -> String {
    let mut made = String::from(if path { "(?:^|\\\\)" } else { "^" });
    let mut rest = pattern.chars().peekable();
    while let Some(c) = rest.next() {
        match c {
            '*' if path && rest.peek() == Some(&'*') => {
                rest.next();
                if rest.peek() == Some(&'\\') {
                    rest.next();
                    made.push_str("(?:.*\\\\)?");
                } else {
                    made.push_str(".*");
                }
            }
            '*' if path => made.push_str("[^\\\\]*"),
            '?' if path => made.push_str("[^\\\\]"),
            '*' => made.push_str(".*"),
            '?' => made.push('.'),
            c => made.push_str(&regex::escape(c.encode_utf8(&mut [0; 4]))),
        }
    }
    made + "$"
}

fn longest_piece(pattern: &str) -> &str {
    pattern.split(['*', '?']).max_by_key(|p| p.len()).unwrap_or("")
}

impl Wanted {
    /// Takes patterns of which a name must fit one.
    fn one_of(&mut self, patterns: &[String]) -> PyResult<()> {
        self.any = patterns.iter().map(|p| regex(&glob(p, false))).collect::<PyResult<_>>()?;
        let pieces: Vec<String> = patterns.iter().map(|p| regex::escape(longest_piece(p))).collect();
        if self.quick.is_none() && !pieces.is_empty() && pieces.iter().all(|p| !p.is_empty()) {
            self.quick = Some(regex(&pieces.join("|"))?);
        }
        Ok(())
    }

    /// Words that must all be in the name; "words in quotes"; *.pdf for a whole name; !word for one that must not be in it;
    /// a word with \ in it is looked for in the path.
    fn words(&mut self, query: &str) -> PyResult<()> {
        let mut words: Vec<(bool, String)> = Vec::new();
        let (mut word, mut not, mut quoted, mut started) = (String::new(), false, false, false);
        for c in query.chars().chain([' ']) {
            match c {
                '"' => (quoted, started) = (!quoted, true),
                c if c.is_whitespace() && (!quoted) => {
                    if !word.is_empty() {
                        words.push((not, std::mem::take(&mut word)));
                    }
                    (not, started) = (false, false);
                }
                '!' if !started => (not, started) = (true, true),
                c => {
                    word.push(c);
                    started = true;
                }
            }
        }
        if quoted && !word.trim().is_empty() {
            words.push((not, word.trim().to_string()));
        }
        let mut longest = String::new();
        let mut plain: Vec<&str> = Vec::new();
        for (not, word) in &words {
            let word_ = word.replace('/', "\\");
            let (path, wild) = (word_.contains('\\'), word_.contains(['*', '?']));
            let pattern = if wild { glob(word_.trim_start_matches('\\'), path) } else { regex::escape(&word_) };
            self.tests.push(Test { regex: regex(&pattern)?, on: if path { On::Path } else { On::Name }, not: *not });
            if !not && (!path || wild) {
                // The last part of a path pattern is for the whole name too.
                let name = longest_piece(word_.rsplit('\\').next().unwrap_or(""));
                if name.len() > longest.len() {
                    longest = name.to_string();
                }
            }
            if !not && !path && !wild {
                plain.push(word);
            }
        }
        self.plain = plain.join(" ").to_lowercase();
        if !longest.is_empty() {
            self.quick = Some(regex(&regex::escape(&longest))?);
        }
        Ok(())
    }

    fn name(&self, name: &[u8]) -> bool {
        self.tests.iter().all(|t| matches!(t.on, On::Path) || t.regex.is_match(name) != t.not)
            && (self.any.is_empty() || self.any.iter().any(|r| r.is_match(name)))
    }

    fn path(&self, path: &str) -> bool {
        self.tests.iter().all(|t| matches!(t.on, On::Name) || t.regex.is_match(path.as_bytes()) != t.not)
    }

    fn by_path(&self) -> bool {
        self.tests.iter().any(|t| matches!(t.on, On::Path))
    }

    fn fact(&self, size: u64, changed: u32) -> bool {
        (self.size.0..=self.size.1).contains(&size) && (self.changed.0..=self.changed.1).contains(&changed)
    }

    /// Lower is better: the very name, the name but for its ending, its start, the start of a word, anywhere.
    fn rank(&self, name: &str) -> u8 {
        if self.plain.is_empty() {
            return 4;
        }
        let name = name.to_lowercase();
        match name.find(&self.plain) {
            _ if name == self.plain => 0,
            Some(0) if name[self.plain.len()..].starts_with('.') && !name[self.plain.len() + 1..].contains('.') => 1,
            Some(0) => 2,
            Some(at) if !name[..at].ends_with(char::is_alphanumeric) => 3,
            _ => 4,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Sort {
    Best,
    Newest,
    Oldest,
    Largest,
    Smallest,
    Name,
}

struct Hit {
    rank: u8,
    folder: bool,
    size: u64,
    changed: u32,
    path: String,
}

/// A hit before its path is made, which most never need.
struct Raw {
    rank: u8,
    dir: u32,
    at: Option<(u32, u32)>, // where the name is in the folder's names; None: the folder itself
    size: u64,
    changed: u32,
    name: Box<str>, // only to sort by it
}

type Key<'a> = (u8, u64, u32, &'a str);

fn compare(sort: Sort, a: Key, b: Key) -> Order {
    let newest = b.2.cmp(&a.2);
    match sort {
        Sort::Best => a.0.cmp(&b.0).then(newest),
        Sort::Newest => newest,
        Sort::Oldest => a.2.cmp(&b.2),
        Sort::Largest => b.1.cmp(&a.1),
        Sort::Smallest => a.1.cmp(&b.1),
        Sort::Name => a.3.cmp(b.3),
    }
}

/// The best `limit` hits at or below folder `base`, in order, and how many there are.
fn search(tree: &Tree, base: u32, deep: bool, skip: &[&str], wanted: &Wanted, sort: Sort, limit: usize) -> (Vec<Hit>, usize) {
    let scope: Vec<u32> = if !deep {
        vec![base]
    } else if base == 0 && skip.is_empty() {
        (0..tree.dirs.len() as u32).collect()
    } else {
        let mut found = vec![base];
        let mut n = 0;
        while n < found.len() {
            let folders = &tree.dirs[found[n] as usize].folders;
            found.extend(folders.iter().filter(|&&c| !skip.iter().any(|s| s.eq_ignore_ascii_case(&tree.dirs[c as usize].name))));
            n += 1;
        }
        found
    };
    let cut = |hits: &mut Vec<Raw>| {
        let key = |h: &Raw| (h.rank, h.size, h.changed);
        if hits.len() > limit && limit > 0 {
            hits.select_nth_unstable_by(limit - 1, |a, b| {
                let ((ar, az, ac), (br, bz, bc)) = (key(a), key(b));
                compare(sort, (ar, az, ac, &a.name), (br, bz, bc, &b.name))
            });
        }
        hits.truncate(limit);
    };
    let next = AtomicUsize::new(0);
    let threads = std::thread::available_parallelism().map_or(4, |n| n.get()).min(scope.len() / 512 + 1);
    let look = || {
        let (mut hits, mut total): (Vec<Raw>, usize) = (Vec::new(), 0);
        loop {
            let from = next.fetch_add(512, Relaxed);
            if from >= scope.len() {
                break;
            }
            for &at in &scope[from..(from + 512).min(scope.len())] {
                let dir = &tree.dirs[at as usize];
                if !dir.live {
                    continue;
                }
                let mut noise = None;
                let mut here = None; // the folder's path
                let mut add = |place: Option<(u32, u32)>, name: &str, size, changed| {
                    if wanted.by_path() {
                        let folder = here.get_or_insert_with(|| tree.path(at).unwrap_or_default());
                        let whole = if place.is_some() { format!("{folder}\\{name}") } else { folder.clone() };
                        if !wanted.path(&whole) {
                            return;
                        }
                    }
                    total += 1;
                    let rank = if sort == Sort::Best {
                        wanted.rank(name) + if *noise.get_or_insert_with(|| in_noise(tree, at)) { 5 } else { 0 }
                    } else {
                        0
                    };
                    let name = if sort == Sort::Name { name.to_lowercase().into() } else { "".into() };
                    hits.push(Raw { rank, dir: at, at: place, size, changed, name });
                };
                if wanted.folders && at != base && wanted.name(dir.name.as_bytes()) && wanted.fact(0, dir.changed) {
                    add(None, &dir.name, 0, dir.changed);
                }
                if wanted.files && !dir.facts.is_empty() {
                    let names = &*dir.names;
                    let (mut start, mut nth) = (0, 0);
                    while start < names.len() {
                        if let Some(quick) = &wanted.quick {
                            let Some(found) = quick.find_at(names, start) else { break };
                            while let Some(end) = names[start..found.start()].iter().position(|&b| b == 0) {
                                start += end + 1;
                                nth += 1;
                            }
                        }
                        let end = start + names[start..].iter().position(|&b| b == 0).unwrap_or(names.len() - start);
                        let (name, fact) = (&names[start..end], dir.facts[nth]);
                        if wanted.fact(fact.size, fact.changed) && wanted.name(name) {
                            let name = std::str::from_utf8(name).unwrap_or("");
                            add(Some((start as u32, end as u32)), name, fact.size, fact.changed);
                        }
                        start = end + 1;
                        nth += 1;
                    }
                }
                if hits.len() > limit.saturating_mul(4).max(4096) {
                    cut(&mut hits);
                }
            }
        }
        cut(&mut hits);
        (hits, total)
    };
    let parts: Vec<(Vec<Raw>, usize)> = std::thread::scope(|scope| {
        let others: Vec<_> = (1..threads).map(|_| scope.spawn(look)).collect();
        let mine = look();
        others.into_iter().filter_map(|t| t.join().ok()).chain([mine]).collect()
    });
    let total = parts.iter().map(|p| p.1).sum();
    let mut raw: Vec<Raw> = parts.into_iter().flat_map(|p| p.0).collect();
    cut(&mut raw);
    let hits = raw.into_iter().filter_map(|h| {
        let mut path = tree.path(h.dir)?;
        if let Some((from, to)) = h.at {
            path.push('\\');
            path.push_str(std::str::from_utf8(&tree.dirs[h.dir as usize].names[from as usize..to as usize]).ok()?);
        }
        Some(Hit { rank: h.rank, folder: h.at.is_none(), size: h.size, changed: h.changed, path })
    });
    let mut hits: Vec<Hit> = hits.collect();
    order(&mut hits, sort);
    (hits, total)
}

fn order(hits: &mut [Hit], sort: Sort) {
    let key = |h: &Hit| h.path.rsplit('\\').next().unwrap_or("").to_lowercase();
    hits.sort_by(|a, b| {
        let (an, bn) = if sort == Sort::Name { (key(a), key(b)) } else { Default::default() };
        compare(sort, (a.rank, a.size, a.changed, &an), (b.rank, b.size, b.changed, &bn))
            .then_with(|| a.path.len().cmp(&b.path.len()))
            .then_with(|| a.path.cmp(&b.path))
    });
}

fn in_noise(tree: &Tree, mut at: u32) -> bool {
    for _ in 0..2000 {
        if at == 0 {
            return false;
        }
        let dir = &tree.dirs[at as usize];
        if NOISE.iter().any(|n| n.eq_ignore_ascii_case(&dir.name)) {
            return true;
        }
        at = dir.parent;
    }
    false
}

// ---- text in files

struct Found {
    path: String,
    count: usize,
    lines: Vec<Value>,
}

fn clip(line: &[u8]) -> String {
    let line = line.strip_suffix(b"\r").unwrap_or(line);
    let text = String::from_utf8_lossy(&line[..line.len().min(2000)]);
    match text.char_indices().nth(400) {
        Some((at, _)) => format!("{}...", &text[..at]),
        None => text.into_owned(),
    }
}

fn text_of(path: &str, most: u64) -> Option<Vec<u8>> {
    let mut file = File::open(verbatim(path)).ok()?;
    let size = file.metadata().ok()?.len();
    if size == 0 || size > most {
        return None;
    }
    let mut head = vec![0; size.min(8192) as usize];
    file.read_exact(&mut head).ok()?;
    let wide = head.starts_with(&[0xff, 0xfe]) || head.starts_with(&[0xfe, 0xff]);
    if !wide && head.contains(&0) {
        return None; // no text
    }
    let mut text = head;
    text.reserve_exact((size as usize).saturating_sub(text.len()) + 1);
    file.read_to_end(&mut text).ok()?;
    if wide {
        let read = if text[0] == 0xff { u16::from_le_bytes } else { u16::from_be_bytes };
        let units: Vec<u16> = text[2..].chunks_exact(2).map(|c| read([c[0], c[1]])).collect();
        text = String::from_utf16_lossy(&units).into_bytes();
    }
    Some(text)
}

fn grep_file(path: &str, text: &[u8], pattern: &Regex, context: usize, most: usize) -> Option<Found> {
    let mut found = Found { path: path.to_string(), count: 0, lines: Vec::new() };
    let (mut from, mut counted, mut line) = (0, 0, 1);
    while let Some(hit) = pattern.find_at(text, from) {
        if hit.start() == text.len() && text.ends_with(b"\n") {
            break; // the nothing after the last line
        }
        line += text[counted..hit.start()].iter().filter(|&&b| b == b'\n').count();
        counted = hit.start();
        let start = text[..hit.start()].iter().rposition(|&b| b == b'\n').map_or(0, |n| n + 1);
        let end = text[hit.start()..].iter().position(|&b| b == b'\n').map_or(text.len(), |n| hit.start() + n);
        found.count += 1;
        if found.lines.len() < most {
            let mut told = json!({"line": line, "text": clip(&text[start..end])});
            if context > 0 {
                let mut before: Vec<String> = text[..start.saturating_sub(1)].rsplit(|&b| b == b'\n').take(context).map(clip).collect();
                before.reverse();
                let after: Vec<String> =
                    text[(end + 1).min(text.len())..].split(|&b| b == b'\n').take(context).map(clip).collect();
                told["before"] = json!(if start == 0 { Vec::new() } else { before });
                told["after"] = json!(if end + 1 >= text.len() { Vec::new() } else { after });
            }
            found.lines.push(told);
        }
        from = end + 1;
        if from > text.len() {
            break;
        }
    }
    (found.count > 0).then_some(found)
}

// ---- for Python

/// Where a search looks: a drive's tree or one made for it, and the folder in it.
enum Place {
    Drive(Arc<Volume>, u32),
    Own(RwLock<Tree>),
}

#[pyclass(frozen)]
struct FileIndex {
    volumes: Vec<Arc<Volume>>,
}

fn told(py: Python<'_>, value: &Value) -> PyResult<Py<PyAny>> {
    Ok(pythonize::pythonize(py, value)?.unbind())
}

/// The path as Windows has it: whole, links followed, the letters as they are written on the disk.
fn real(path: &str) -> PyResult<String> {
    let whole = fs::canonicalize(path).map_err(|e| PyOSError::new_err(format!("{path}: {e}")))?;
    let text = whole.to_string_lossy();
    let text = match text.strip_prefix("\\\\?\\UNC\\") {
        Some(share) => format!("\\\\{share}"),
        None => text.strip_prefix("\\\\?\\").unwrap_or(&text).to_string(),
    };
    Ok(text.trim_end_matches('\\').to_string())
}

impl FileIndex {
    /// Where to look, and what to tell about it.
    fn places(&self, path: Option<&str>, until: Instant) -> (Vec<Place>, Vec<String>) {
        let mut notes = Vec::new();
        let left = || until.saturating_duration_since(Instant::now()).min(Duration::from_secs(3));
        let Some(path) = path else {
            for volume in &self.volumes {
                if !volume.ready.load(Relaxed) {
                    notes.push(format!("{} is being indexed for the first time: only what was found so far is here", volume.top));
                }
            }
            std::thread::scope(|scope| {
                let ready = self.volumes.iter().filter(|v| v.ready.load(Relaxed));
                let waits: Vec<_> = ready.map(|v| (v, scope.spawn(|| v.refresh(left())))).collect();
                for (volume, wait) in waits {
                    if !wait.join().unwrap_or(false) {
                        notes.push(format!("{} is still catching up with the newest changes", volume.top));
                    }
                }
            });
            return (self.volumes.iter().map(|v| Place::Drive(v.clone(), 0)).collect(), notes);
        };
        if let Some(volume) = self.volumes.iter().find(|v| path.get(..2) == Some(&v.top) && v.ready.load(Relaxed)) {
            let fresh = volume.refresh(left());
            let base = reading(&volume.tree).find(&path[2..]);
            if let Some(base) = base {
                if !fresh {
                    notes.push(format!("{} is still catching up with the newest changes", volume.top));
                }
                return (vec![Place::Drive(volume.clone(), base)], notes);
            }
        }
        let tree = RwLock::new(Tree::new(path.to_string(), false));
        let start = reading(&tree).job(0).into_iter().collect();
        let whole = walk(&tree, start, Some(until), || ());
        if !whole {
            notes.push("The folder is not indexed and too large to read in the time given: only a part was searched".into());
        }
        (vec![Place::Own(tree)], notes)
    }

    #[allow(clippy::too_many_arguments)]
    fn hits(&self, places: &[Place], deep: bool, skip: &[&str], wanted: &Wanted, sort: Sort, limit: usize) -> (Vec<Hit>, usize) {
        let mut all = Vec::new();
        let mut total = 0;
        for place in places {
            let (tree, base) = match place {
                Place::Drive(volume, base) => (reading(&volume.tree), *base),
                Place::Own(tree) => (reading(tree), 0),
            };
            if tree.dirs.get(base as usize).is_none_or(|d| !d.live) {
                continue;
            }
            let (mut hits, count) = if deep {
                search(&tree, base, true, skip, wanted, sort, limit)
            } else {
                shallow(&tree, base, wanted, sort, limit)
            };
            all.append(&mut hits);
            total += count;
        }
        order(&mut all, sort);
        all.truncate(limit);
        (all, total)
    }
}

/// Only what is directly in `base`.
fn shallow(tree: &Tree, base: u32, wanted: &Wanted, sort: Sort, limit: usize) -> (Vec<Hit>, usize) {
    let (mut hits, mut total) =
        if wanted.files { search(tree, base, false, &[], wanted, sort, limit) } else { Default::default() };
    if wanted.folders {
        for &child in &tree.dirs[base as usize].folders {
            let dir = &tree.dirs[child as usize];
            let Some(path) = tree.path(child) else { continue };
            if wanted.name(dir.name.as_bytes()) && wanted.fact(0, dir.changed) && wanted.path(&path) {
                total += 1;
                hits.push(Hit { rank: wanted.rank(&dir.name), folder: true, size: 0, changed: dir.changed, path });
            }
        }
        order(&mut hits, sort);
        hits.truncate(limit);
    }
    (hits, total)
}

#[pymethods]
impl FileIndex {
    /// Starts to index at once, in threads of its own. `folder` keeps the indexes. `drives` like "C:"; without it all
    /// fixed NTFS drives.
    #[new]
    #[pyo3(signature = (folder, drives=None))]
    fn new(folder: PathBuf, drives: Option<Vec<String>>) -> PyResult<FileIndex> {
        fs::create_dir_all(&folder)?;
        for old in fs::read_dir(&folder)?.flatten() {
            // A save that a process did not live to finish.
            let hours = old.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).unwrap_or_default();
            if old.path().extension().is_some_and(|e| e == "part") && hours > Duration::from_secs(3600) {
                let _ = fs::remove_file(old.path());
            }
        }
        let there = ntfs_drives();
        let wanted = |top: &String| drives.as_ref().is_none_or(|d| d.iter().any(|d| d.eq_ignore_ascii_case(top)));
        let mut volumes = Vec::new();
        for top in there.into_iter().filter(wanted) {
            let volume = Arc::new(Volume {
                file: folder.join(format!("{}.index", &top[..1])),
                tree: RwLock::new(Tree::new(top.clone(), true)),
                top,
                ready: AtomicBool::new(false),
                walking: AtomicBool::new(false),
                again: AtomicBool::new(false),
                turns: Mutex::new((0, 0)),
                turn: Condvar::new(),
                trouble: Mutex::new(None),
                saving: AtomicBool::new(false),
                unsaved: Mutex::new(None),
            });
            let own = volume.clone();
            std::thread::Builder::new().name(format!("files {}", volume.top)).spawn(move || own.keep())?;
            volumes.push(volume);
        }
        Ok(FileIndex { volumes })
    }

    fn status(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let drives: Vec<Value> = py.detach(|| {
            let one = |v: &Arc<Volume>| {
                let tree = reading(&v.tree);
                json!({"drive": v.top, "ready": v.ready.load(Relaxed), "walking": v.walking.load(Relaxed), "files": tree.files,
                       "folders": tree.folders(), "trouble": lock(&v.trouble).clone().or_else(|| lock(&v.unsaved).clone())})
            };
            self.volumes.iter().map(one).collect()
        });
        told(py, &json!(drives))
    }

    /// Walks the drives again. The index there is answers until then.
    fn rebuild(&self) {
        for volume in &self.volumes {
            volume.again.store(true, Relaxed);
            lock(&volume.turns).0 += 1;
            volume.turn.notify_all();
        }
    }

    #[pyo3(signature = (query, path=None, names=vec![], kind="any", regex_query=false, deep=true, size=(0, u64::MAX),
                        changed=(0, u32::MAX), sort="best", limit=50, seconds=20.0))]
    #[allow(clippy::too_many_arguments)]
    fn search(
        &self, py: Python<'_>, query: &str, path: Option<&str>, names: Vec<String>, kind: &str, regex_query: bool, deep: bool,
        size: (u64, u64), changed: (u32, u32), sort: &str, limit: usize, seconds: f64,
    ) -> PyResult<Py<PyAny>> {
        let mut wanted = Wanted { size, changed, ..Default::default() };
        (wanted.files, wanted.folders) = match kind {
            "any" => (true, true),
            "file" => (true, false),
            "folder" => (false, true),
            _ => return Err(PyValueError::new_err("kind is any, file or folder")),
        };
        if regex_query {
            wanted.tests.push(Test { regex: regex(query)?, on: On::Name, not: false });
        } else {
            wanted.words(query)?;
        }
        wanted.one_of(&names)?;
        let sort = match sort {
            "best" => Sort::Best,
            "newest" => Sort::Newest,
            "oldest" => Sort::Oldest,
            "largest" => Sort::Largest,
            "smallest" => Sort::Smallest,
            "name" => Sort::Name,
            _ => return Err(PyValueError::new_err("sort is best, newest, oldest, largest, smallest or name")),
        };
        let path = path.map(real).transpose()?;
        let answer = py.detach(|| {
            let (places, notes) = self.places(path.as_deref(), Instant::now() + Duration::from_secs_f64(seconds.clamp(0.1, 600.0)));
            let (hits, total) = self.hits(&places, deep, &[], &wanted, sort, limit.max(1));
            let list: Vec<Value> = hits
                .into_iter()
                .map(|h| json!({"path": h.path, "folder": h.folder, "size": h.size, "changed": h.changed}))
                .collect();
            json!({"total": total, "results": list, "notes": notes})
        });
        told(py, &answer)
    }

    /// Lines with `pattern` in the files at or below `path`, the files changed last first.
    #[pyo3(signature = (pattern, path, names=vec![], ignore_case=false, context=0, limit=100, per_file=20, everything=false,
                        most=50 << 20, seconds=20.0))]
    #[allow(clippy::too_many_arguments)]
    fn grep(
        &self, py: Python<'_>, pattern: &str, path: &str, names: Vec<String>, ignore_case: bool, context: usize, limit: usize,
        per_file: usize, everything: bool, most: u64, seconds: f64,
    ) -> PyResult<Py<PyAny>> {
        let pattern = RegexBuilder::new(pattern)
            .case_insensitive(ignore_case)
            .multi_line(true)
            .crlf(true)
            .build()
            .map_err(|e| PyValueError::new_err(format!("invalid regex: {e}")))?;
        let mut wanted = Wanted { files: true, size: (1, most), changed: (0, u32::MAX), ..Default::default() };
        wanted.one_of(&names)?;
        let path = real(path)?;
        let until = Instant::now() + Duration::from_secs_f64(seconds.clamp(0.1, 600.0));
        let answer = py.detach(|| {
            let (files, mut notes) = if Path::new(&verbatim(&path)).is_file() {
                (vec![path.clone()], Vec::new())
            } else {
                let (places, notes) = self.places(Some(&path), until);
                let skip: &[&str] = if everything { &[] } else { &NO_TEXT };
                let (hits, _) = self.hits(&places, true, skip, &wanted, Sort::Newest, usize::MAX);
                (hits.into_iter().map(|h| h.path).collect(), notes)
            };
            let (next, lines, late) = (AtomicUsize::new(0), AtomicUsize::new(0), AtomicBool::new(false));
            let found = Mutex::new(Vec::new());
            let threads = std::thread::available_parallelism().map_or(4, |n| n.get()).min(files.len().max(1));
            std::thread::scope(|scope| {
                for _ in 0..threads {
                    scope.spawn(|| {
                        // The files are taken in order, so what comes before the last one taken is whole.
                        while lines.load(Relaxed) < limit {
                            if Instant::now() > until {
                                late.store(true, Relaxed);
                                return;
                            }
                            let n = next.fetch_add(1, Relaxed);
                            let Some(file) = files.get(n) else { return };
                            let Some(text) = text_of(file, most) else { continue };
                            if let Some(hit) = grep_file(file, &text, &pattern, context, per_file) {
                                lines.fetch_add(hit.lines.len().max(1), Relaxed);
                                lock(&found).push((n, hit));
                            }
                        }
                    });
                }
            });
            let read = next.load(Relaxed).min(files.len());
            let mut found = found.into_inner().unwrap_or_else(|e| e.into_inner());
            found.sort_by_key(|f| f.0);
            let mut left = limit;
            let mut told = Vec::new();
            let mut cut = read < files.len();
            for (_, mut hit) in found {
                if left == 0 {
                    cut = true;
                    break;
                }
                hit.lines.truncate(left);
                left -= hit.lines.len().max(1).min(left);
                told.push(json!({"path": hit.path, "count": hit.count, "lines": hit.lines}));
            }
            if late.load(Relaxed) {
                notes.push(format!("The time was up: {read} of {} files were searched, the newest first", files.len()));
            }
            json!({"files": told, "searched": read, "of": files.len(), "more": cut, "notes": notes})
        });
        told(py, &answer)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<FileIndex>()
}
