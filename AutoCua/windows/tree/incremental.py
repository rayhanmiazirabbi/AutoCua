"""Keeps the last accessibility tree and reads again only what changed on the screen since.

A full scan reads the front window whole: 50 to 500 ms. Most steps change a small part of it, and the smallest
container around that part is read in a few milliseconds. So a scan
    compares the screen with what it was before the last read,
    finds the smallest known element around each changed area,
    asks what is on screen at points of that area: an element that is not in what was read (a menu drawn over the
    page, held somewhere else in the tree) makes it read more, up to everything,
    puts the new part in place of the old one; the rest of the scan (OCR text, numbers, boxes) works as always.

A changed area is read again by the next scan too: browsers and web based apps paint first and fill in their tree
after. Whatever is in doubt is a full scan: another window or place, an overlay or menu, a large change, a part
that moved, and now and then for no reason but age.

AUTOCUA_SCAN=full in the environment turns this off.
"""
import asyncio
import atexit
import logging
import os
import threading
import time
import weakref
from ctypes import wintypes

import numpy as np
import win32gui

logger = logging.getLogger(__name__)

TILE = 16
LARGE = 0.4             # of the screen changed: everything is read
FULL_SECONDS = 60.0     # a tree this old is read whole again
FULL_PARTS = 25         # and so is one put together from this many parts
CLIMBS = 3
GA_ROOTOWNER = 3
WM_NCHITTEST, HTNOWHERE, HTCLIENT, SMTO_ABORTIFHUNG = 0x84, 0, 1, 2
POINTS = 24             # looked at in the changed areas together, one in each at least
OCR_PAD = 24
# What an element around a changed part must still say of itself (its name can be made of its content):
# rectangle, type, name, focusable, enabled, off screen, value, toggle state.
_OWN = (30001, 30003, 30005, 30009, 30010, 30022, 30045, 30086)


class NotSure(Exception):
    """Only a full scan can answer. Its text says why."""


class Node:
    """One element of the read tree, listed or not, and what is needed to read it again."""
    __slots__ = ("element", "rect", "depth", "clips", "parent", "children", "own", "into", "disabled", "id")

    def entries(self):
        return [self.own] if self.own is not None else [e for child in self.children for e in child.entries()]

    def walk(self):
        todo = [self]
        while todo:
            node = todo.pop()
            yield node
            todo.extend(node.children)

    def above(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


def changed_squares(before, now):
    """{(x, y): box} of the TILE squares in which two pictures of one size differ; the box is around the pixels that
    do. None when they are more than LARGE of the picture."""
    a, b = np.asarray(before), np.asarray(now)
    height, width = a.shape[:2]
    across = -(-width // TILE)
    rows = np.flatnonzero((a != b).reshape(height, -1).any(axis=1))
    if not rows.size:
        return {}
    ys, xs = np.nonzero((a[rows] != b[rows]).any(axis=2))
    ys = rows[ys]
    where = ys // TILE * across + xs // TILE
    order = np.argsort(where, kind="stable")
    where, ys, xs = where[order], ys[order], xs[order]
    numbers, starts = np.unique(where, return_index=True)
    if numbers.size > LARGE * across * -(-height // TILE):
        return None
    edges = zip(np.minimum.reduceat(xs, starts).tolist(), np.minimum.reduceat(ys, starts).tolist(),
                (np.maximum.reduceat(xs, starts) + 1).tolist(), (np.maximum.reduceat(ys, starts) + 1).tolist())
    return {(n % across, n // across): box for n, box in zip(numbers.tolist(), edges)}


def around(boxes):
    left, top, right, bottom = zip(*boxes)
    return min(left), min(top), max(right), max(bottom)


def areas_of(squares):
    """Changed squares as separate areas, [(box, squares)]: those within two squares of each other are one."""
    left, areas = dict(squares), []
    while left:
        todo, found = [left.popitem()], {}
        while todo:
            (x, y), box = todo.pop()
            found[x, y] = box
            for dx in range(-2, 3):
                for dy in range(-2, 3):
                    near = (x + dx, y + dy)
                    if near in left:
                        todo.append((near, left.pop(near)))
        areas.append((around(found.values()), found))
    return areas


def touches(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def cut(box, to):
    return max(box[0], to[0]), max(box[1], to[1]), min(box[2], to[2]), min(box[3], to[3])


_all = weakref.WeakSet()
_newest = None              # the tree that was read last, weakly


def newest(hwnd):
    """The kept tree of a window, when it is the one that was read last; else None. For the check of an action
    (engine/observe.py): only for the thread that scans, and between its scans."""
    kept = _newest() if _newest is not None else None
    if kept is None or kept._root is None or kept._facts["hwnd"] != hwnd or kept.thread != threading.get_ident():
        return None
    return kept


@atexit.register
def _let_go():
    """Kept elements are COM objects: a program that ends with them after COM has ended hangs."""
    for kept in list(_all):
        kept._forget()


class KeptTree:
    """The kept tree of one scanner. `scan` is the scanner's scan_elements."""

    def __init__(self, scanner):
        self.scanner = weakref.proxy(scanner)           # not a cycle: the elements go when the scanner does
        _all.add(self)
        self.thread = None              # the one that scanned last
        self.last = {"kind": None, "why": None}         # what the last scan was: "full", "part" or "same", and why
        self._recording, self._open, self._roots = False, None, []
        self._forget()

    def _forget(self):
        self._root = self._picture = self._facts = None
        self._again = None              # changed areas the next scan reads once more; None: everything
        self._full_at, self._parts = 0.0, 0
        self._lines, self._taskbar_disabled = [], []

    # ---- the walk of the tree, seen from here

    def visit(self, element, tree_list, depth, clip_stack):
        """Walk one element (UIElementScanner._scan_cached_node) and note it."""
        scanner = self.scanner
        if not self._recording:
            return scanner._scan_cached_node(element, tree_list, depth, clip_stack)
        node = Node()
        node.element, node.depth, node.clips, node.into = element, depth, clip_stack, tree_list
        node.parent, node.children, node.own, node.id = self._open, [], None, None
        try:
            r = element.CachedBoundingRectangle
            node.rect = (r.left, r.top, r.right, r.bottom)
            kind = element.CachedControlType
            node.disabled = kind == 50000 and not element.CachedIsEnabled
        except Exception:
            node.rect, node.disabled = (0, 0, 0, 0), False
        if self._open is None:
            self._roots.append(node)
        else:
            self._open.children.append(node)
        start, self._open = len(tree_list), node
        try:
            scanner._scan_cached_node(element, tree_list, depth, clip_stack)
        finally:
            self._open = node.parent
        if len(tree_list) > start and not any(child.into is tree_list for child in node.children):
            node.own = tree_list[start]
        for child in node.children:
            child.into = None               # only needed to tell, above, whose entries these are

    # ---- a scan

    def scan(self):
        global _newest
        _newest, self.thread = weakref.ref(self), threading.get_ident()
        if os.environ.get("AUTOCUA_SCAN", "").strip().lower() == "full":
            self._forget()
            self.scanner.picture = None
            self.last = {"kind": "full", "why": "asked for"}
            return self.scanner._scan_everything()
        try:
            picture = self.scanner._grab_screen()       # before anything is read: what changes meanwhile is seen next time
        except OSError:
            picture = None                              # the secure desktop
        self.scanner.picture = picture
        areas, self._read_count, self._ocr_ms = None, 0, 0.0
        try:
            areas = self._changes(picture)
            kind = self._update(picture, areas)
            self.last = {"kind": kind, "why": None, "elements_read": self._read_count, "ocr_ms": self._ocr_ms}
        except NotSure as e:
            self._everything(picture, areas, str(e))
        except Exception as e:
            logger.info("incremental scan: %r", e)
            self._everything(picture, areas, repr(e))

    def _everything(self, picture, areas, why):
        scanner = self.scanner
        self._forget()
        self._recording, self._open, self._roots = True, None, []
        try:
            scanner._scan_everything()
        finally:
            self._recording = False
        self.last = {"kind": "full", "why": why}
        roots, self._roots = self._roots, []
        top = scanner.top_layer_info or {}
        if picture is None or not roots or top.get("type") != "app" or not top.get("hwnd") or scanner.second_layer_info:
            return
        root = roots[-1]
        # Found by the Win32 or the raw scan alone: those are not kept.
        if len([e for e in scanner.element_tree if e.get("source") != "ocr"]) != len(root.entries()):
            return
        self._root, self._picture, self._facts = root, picture, self._facts_of(top)
        self._again = areas
        self._full_at, self._lines = time.monotonic(), scanner.ocr_words
        self._note_taskbar_disabled()

    def _facts_of(self, top):
        hwnd = top["hwnd"]
        taskbar = win32gui.FindWindow("Shell_TrayWnd", None)
        return {"hwnd": hwnd, "class": top["class"], "name": top["name"], "place": win32gui.GetWindowRect(hwnd),
                "taskbar": self.scanner.taskbar_visible,
                "taskbar_place": win32gui.GetWindowRect(taskbar) if taskbar else (0, 0, 0, 0)}

    def _changes(self, picture):
        """The areas that changed since the last read; raises NotSure when there is nothing to go by."""
        if self._root is None or picture is None:
            raise NotSure("nothing kept")
        if picture.size != self._picture.size:
            raise NotSure("another resolution")
        squares = changed_squares(self._picture, picture)
        if squares is None:
            raise NotSure("a large change")
        return areas_of(squares)

    def _update(self, picture, areas):
        from . import element as tree

        scanner, facts = self.scanner, self._facts
        if self._again is None:
            raise NotSure("read a second time")
        if time.monotonic() - self._full_at > FULL_SECONDS or self._parts >= FULL_PARTS:
            raise NotSure("age")
        layers = tree.get_topmost_layers()
        top = layers["top_layer"]
        if not top or top["type"] != "app" or layers["second_layer"]:
            raise NotSure("an overlay or a menu")
        scanner.top_layer_info, scanner.second_layer_info = top, None
        scanner._update_taskbar_visibility()
        now = self._facts_of(top)
        if any(now[k] != facts[k] for k in facts if k != "name"):
            raise NotSure("another window or place")
        browser = scanner._is_browser
        scanner.application_name = top["name"]
        scanner._is_browser = scanner._is_browser_app()
        if scanner._is_browser != browser:
            raise NotSure("another kind of window")

        changed = {}
        for _, squares in areas + self._again:
            for square, box in squares.items():
                changed[square] = around([box, changed.get(square, box)])
        todo = areas_of(changed)
        on_taskbar = [a for a in todo if touches(a[0], now["taskbar_place"])] if now["taskbar"] else []
        in_window = [a for a in todo if touches(a[0], now["place"])]
        scanner.disabled_button_rects, scanner.elements_to_draw = [], []
        ocr = threading.Thread(target=self._read_lines, args=(picture, areas))
        ocr.start()
        old_taskbar, scanner.taskbar_thread = scanner.taskbar_tree, None
        if on_taskbar:
            scanner.taskbar_tree = []
            scanner._start_taskbar_scan()
        try:
            l, t, r, b = now["place"]
            scanner.app_rect = tree.Rect(l, t, r, b)
            self._read_parts(tree, self._seen_in(now["hwnd"], now["place"], in_window))
        finally:
            ocr.join()
            if scanner.taskbar_thread is not None:
                scanner.taskbar_thread.join()
                scanner.taskbar_thread = None
        if on_taskbar:
            if not scanner.taskbar_tree and old_taskbar:
                raise NotSure("the taskbar could not be read")
            self._note_taskbar_disabled()
        if now["name"] != facts["name"]:
            for node in self._root.walk():              # what is named as the window is, is named anew with it
                if node.own is not None and node.own["name"] == facts["name"]:
                    node.own["name"] = now["name"]
        self._finish(tree)
        browser_type = scanner._detect_browser_type()
        if browser_type and scanner._is_browser_loading_from_tree(browser_type):
            raise NotSure("a page is loading")          # the full scan waits for it
        self._picture, self._facts, self._again = picture, now, areas
        self._parts += bool(todo)
        return "part" if todo else "same"

    def _note_taskbar_disabled(self):
        app = {tuple(n.rect) for n in self._root.walk() if n.disabled}
        self._taskbar_disabled = [r for r in self.scanner.disabled_button_rects
                                  if (r.left, r.top, r.right, r.bottom) not in app]

    # ---- the changed areas

    @staticmethod
    def _seen_in(hwnd, place, areas):
        """The areas without what another program's window covers: a change there is that window's."""
        mine = {}
        for _, squares in areas:
            for square, box in squares.items():
                box = cut(box, place)
                if box[0] >= box[2] or box[1] >= box[3]:
                    continue
                try:
                    at = win32gui.WindowFromPoint(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
                    if win32gui.GetAncestor(at, GA_ROOTOWNER) not in (hwnd, 0):
                        continue
                except win32gui.error:
                    pass                    # it closed just now
                mine[square] = box
        return areas_of(mine)

    def _read_parts(self, tree, areas):
        if not areas:
            return
        known, size = {}, 0
        for node in self._root.walk():
            size += 1
            if node.id is None:
                node.id = self._id(node.element)
            known[node.id] = node
        same = {}                       # element around a part: does it still say the same of itself
        parts = {}                      # element to read again: what must be found in it
        for box, squares in areas:
            for anchor, strangers in self._plan(tree, box, squares, known, same, max(1, POINTS // len(areas))):
                parts.setdefault(anchor, set()).update(strangers)
        climbs = 0
        while parts:
            for anchor in list(parts):  # one inside another is read with it
                around = next((n for n in anchor.above() if n in parts), None)
                if around is not None:
                    parts[around] |= parts.pop(anchor)
            if climbs > CLIMBS or any(a.parent is None for a in parts) \
                    or sum(1 for a in parts for _ in a.walk()) > size * 0.6:
                fresh = self._read(tree, self._root, set())     # the window whole, but not the rest of a full scan
                if fresh is None:
                    raise NotSure("the window could not be read")
                self._root = fresh
                return
            anchor, strangers = parts.popitem()
            fresh = self._read(tree, anchor, strangers)
            if fresh is not None:
                siblings = anchor.parent.children
                siblings[siblings.index(anchor)] = fresh
                continue
            climbs += 1
            parts.setdefault(anchor.parent, set()).update(strangers)

    def _plan(self, tree, box, squares, known, same, points):
        """[(an element to read again for an area, ids that must be found in it)]."""
        anchor = self._around(box)
        if len(squares) > points:       # not each square is looked at: one level up, to be safe
            anchor = anchor.parent or anchor
        hits = self._at_points(tree, box, squares, points)
        if hits is None:
            return [(self._root, ())]
        if not hits:
            return []                   # the title bar alone: _update gives what is named as the window the new name

        def still(node):
            if node not in same:
                same[node] = self._says_the_same(tree, node)
            return same[node]

        for node in list(anchor.above()):
            if node.own is not None and not still(node):
                anchor = node.parent or node
        plan = [(anchor, ())]
        for hit, element in hits.items():
            if hit not in known:        # new: read what it hangs on, which can be far from what it is drawn on
                on = self._known_above(tree, element, known)
                plan.append((on or self._root, (hit,)))
        # What was listed in the area and is not read with the rest: a menu that closed is only missing.
        for node in known.values():
            if node.own is not None and touches(node.rect, box) and not self._inside(node, anchor) \
                    and not self._inside(anchor, node) and any(touches(node.rect, b) for b in squares.values()) and not still(node):
                plan.append((node.parent or node, ()))
        return plan

    def _known_above(self, tree, element, known):
        walker, request = tree._uia.RawViewWalker, tree._get_point_cache_request()
        for _ in range(60):
            element = walker.GetParentElementBuildCache(element, request)
            if not element:
                return None
            node = known.get(self._id(element))
            if node is not None:
                return node
        return None

    def _around(self, box):
        """The smallest known element that holds all of an area. Not the deepest: pages lay large empty ones on top."""
        best, least = self._root, None
        for node in self._root.walk():
            r = node.rect
            if r[0] <= box[0] and r[1] <= box[1] and r[2] >= box[2] and r[3] >= box[3]:
                size = (r[2] - r[0]) * (r[3] - r[1])
                if least is None or (size, -node.depth) < least:
                    best, least = node, (size, -node.depth)
        return best

    @staticmethod
    def _says_the_same(tree, node):
        try:
            now = node.element.BuildUpdatedCache(tree._get_own_cache_request())
            return all(now.GetCachedPropertyValue(p) == node.element.GetCachedPropertyValue(p) for p in _OWN)
        except Exception:
            return False

    @staticmethod
    def _inside(node, of):
        return node is of or any(n is of for n in node.above())

    @staticmethod
    def _id(element):
        try:
            return tuple(element.GetCachedPropertyValue(30000))
        except Exception:
            return id(element)

    def _at_points(self, tree, box, squares, points):
        """What UI Automation says is at points of an area: {runtime id: element}, or None when it does not say."""
        request = tree._get_point_cache_request()
        inside = [((b[0] + b[2]) // 2, (b[1] + b[3]) // 2) for _, b in sorted(squares.items())]
        step = max(1, -(-len(inside) // points))
        found = {}
        for x, y in inside[step // 2::step] or inside[:1]:
            try:
                element = tree._uia.ElementFromPointBuildCache(wintypes.POINT(x, y), request)
                found[self._id(element)] = element
            except Exception:           # "access denied": a title bar, or an unseen window of a program with more rights
                if not self._on_frame(x, y):
                    return None
        return found

    def _on_frame(self, x, y):
        """Is a point on the window's title bar or border? The window says so itself."""
        try:
            _, part = win32gui.SendMessageTimeout(self._facts["hwnd"], WM_NCHITTEST, 0, y << 16 | x & 0xFFFF,
                                                  SMTO_ABORTIFHUNG, 100)
        except win32gui.error:
            return False
        return part not in (HTNOWHERE, HTCLIENT)

    def _read(self, tree, anchor, strangers):
        """The element as it is now, as a Node with all below it; None when that does not account for the change."""
        scanner = self.scanner
        try:
            element = anchor.element.BuildUpdatedCache(tree._get_scan_cache_request())
            r = element.CachedBoundingRectangle
        except Exception:
            return None                 # it is gone
        if (r.left, r.top, r.right, r.bottom) != anchor.rect:
            return None                 # it moved or grew: so did what is beside it
        if strangers and not strangers <= scanner._cached_runtime_ids_below(element) | {self._id(element)}:
            return None
        self._recording, self._open, self._roots = True, None, []
        try:
            scanner._scan_cached_recursive(element, [], anchor.depth, anchor.clips)
        finally:
            self._recording = False
        fresh, self._roots = self._roots[0], []
        fresh.parent = anchor.parent
        self._read_count += sum(1 for _ in fresh.walk())
        return fresh

    def look_at(self, box):
        """[(name, type, rectangle)] of what is in a box now, as its elements say it. The smallest known element around
        it is read again, and nothing that is kept changes: the next scan sees the same difference. [] when that
        element is gone, or is the whole window: too much to read for a look."""
        from . import element as tree

        around = self._around(box)
        if around is self._root:
            return []
        found = []
        try:
            todo = [around.element.BuildUpdatedCache(tree._get_scan_cache_request())]
            while todo and len(found) < 400:
                element = todo.pop()
                r = element.CachedBoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
                if touches(rect, box):
                    found.append((element.CachedName or "", element.CachedControlType, rect))
                children = element.GetCachedChildren()
                if children:
                    todo.extend(children.GetElement(i) for i in range(children.Length))
        except Exception:
            pass
        return found

    # ---- the text OCR reads

    def _read_lines(self, picture, areas):
        """Read the changed areas again and keep the other lines."""
        from .ocr_detection import _run_ocr

        began, whole = time.perf_counter(), (0, 0) + picture.size
        boxes = [cut((b[0] - OCR_PAD, b[1] - OCR_PAD, b[2] + OCR_PAD, b[3] + OCR_PAD), whole) for b, _ in areas]
        lines = list(self._lines)
        place = lambda line: (line["left"], line["top"], line["right"], line["bottom"])     # noqa: E731
        grown = True
        while grown:                    # over whole lines, and one box for those that touch
            grown = False
            for i, box in enumerate(boxes):
                for other in [place(n) for n in lines] + boxes[i + 1:]:
                    if touches(box, other) and cut(box, other) != other:
                        box = (min(box[0], other[0]), min(box[1], other[1]), max(box[2], other[2]), max(box[3], other[3]))
                        grown = True
                boxes[i] = box
            boxes = [b for i, b in enumerate(boxes)
                     if not any(cut(b, o) == b and (o != b or j < i) for j, o in enumerate(boxes) if j != i)]
        if len(boxes) > 4 or sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes) > whole[2] * whole[3] * LARGE:
            boxes = [whole]
        try:
            for box in boxes:
                found = asyncio.run(_run_ocr(picture.crop(box)))
                lines = [n for n in lines if not touches(place(n), box)]
                lines += [{"text": n["text"], "left": n["left"] + box[0], "top": n["top"] + box[1],
                           "right": n["right"] + box[0], "bottom": n["bottom"] + box[1]} for n in found]
        except Exception as e:
            logger.info("incremental scan: OCR: %r", e)
            return
        self._ocr_ms = round((time.perf_counter() - began) * 1000, 1)
        self._lines = sorted(lines, key=lambda n: (n["top"], n["left"]))

    # ---- the result, as a full scan leaves it

    def _finish(self, tree):
        scanner = self.scanner
        scanner.found_elements = {kind: [] for kind, c in scanner.config.items() if c["track"]}
        for node in self._root.walk():
            own = node.own
            if own is None:
                continue
            own.pop("browser_top_layer", None)
            own.pop("browser_second_layer", None)
            own["children"] = [e for child in node.children for e in child.entries()]
            scanner._split_browser_popup(own)
            scanner.found_elements.setdefault(own["type"], []).append(own)
        scanner.element_tree = self._root.entries()
        scanner.win32_elements, scanner.raw_uia_elements, scanner.second_layer_tree = [], [], []
        scanner.disabled_button_rects = [tree.Rect(*n.rect) for n in self._root.walk() if n.disabled]
        scanner.disabled_button_rects += self._taskbar_disabled
        scanner.ocr_words = self._lines
        scanner._number_and_place()
