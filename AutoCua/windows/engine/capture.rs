//! Screen capture for windows/engine/capture.py: one monitor (or window) at a time, by one of three ways.
//!
//!   "dxgi"  DXGI Desktop Duplication. Windows says what changed (dirty and move rectangles).
//!   "wgc"   Windows Graphics Capture. It says so too, from Windows 11 24H2 on.
//!   "gdi"   BitBlt. It says nothing, so each picture is compared with the one before.
//!
//! A Capture is a session that stays open. It keeps ONE picture, the newest: `acquire` takes in what has
//! changed since the last call and reports it, and whatever happened in between is one change, not a queue.
//! With dxgi and wgc the picture is kept in the graphics card's memory, and only changed rectangles are
//! carried to the CPU, when somebody reads them (`read`, or `acquire(read=True)`).
//!
//! Pixels are four bytes: blue, green, red, unused. Rectangles are (left, top, right, bottom) from the
//! picture's own top left corner. Times named *_ns are on the clock of Python's time.perf_counter_ns.
//! The mouse pointer is in no picture, as with the GDI capture used before.

use std::ffi::c_void;
use std::mem::size_of;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use windows::core::{IInspectable, Interface};
use windows::Foundation::TypedEventHandler;
use windows::Graphics::Capture::{
    Direct3D11CaptureFramePool, GraphicsCaptureDirtyRegionMode, GraphicsCaptureItem, GraphicsCaptureSession,
};
use windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
use windows::Graphics::DirectX::DirectXPixelFormat;
use windows::Win32::Foundation::{HMODULE, HWND, RECT};
use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_UNKNOWN};
use windows::Win32::Graphics::Direct3D11::*;
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_MODE_ROTATION_IDENTITY, DXGI_MODE_ROTATION_UNSPECIFIED, DXGI_SAMPLE_DESC,
};
use windows::Win32::Graphics::Dxgi::*;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::Com::CoIncrementMTAUsage;
use windows::Win32::System::Performance::{QueryPerformanceCounter, QueryPerformanceFrequency};
use windows::Win32::System::WinRT::Direct3D11::{CreateDirect3D11DeviceFromDXGIDevice, IDirect3DDxgiInterfaceAccess};
use windows::Win32::System::WinRT::Graphics::Capture::IGraphicsCaptureItemInterop;
use windows::Win32::UI::HiDpi::{SetThreadDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};

type Res<T> = Result<T, String>;

/// More changed rectangles than this are carried as the one box around them.
const MAX_RECTS: usize = 128;
/// Side of the squares two pictures are compared by.
const TILE: usize = 32;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Area {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

impl Area {
    fn width(&self) -> i32 {
        self.right - self.left
    }
    fn height(&self) -> i32 {
        self.bottom - self.top
    }
    fn cut(&self, width: i32, height: i32) -> Option<Area> {
        let a = Area {
            left: self.left.max(0),
            top: self.top.max(0),
            right: self.right.min(width),
            bottom: self.bottom.min(height),
        };
        (a.right > a.left && a.bottom > a.top).then_some(a)
    }
    fn tuple(&self) -> (i32, i32, i32, i32) {
        (self.left, self.top, self.right, self.bottom)
    }
}

fn around(areas: &[Area]) -> Option<Area> {
    areas.iter().copied().reduce(|a, b| Area {
        left: a.left.min(b.left),
        top: a.top.min(b.top),
        right: a.right.max(b.right),
        bottom: a.bottom.max(b.bottom),
    })
}

/// Cut to the picture, and one box when there are too many to be worth handling apart.
fn tidy(areas: Vec<Area>, width: i32, height: i32) -> Vec<Area> {
    let mut inside: Vec<Area> = areas.iter().filter_map(|a| a.cut(width, height)).collect();
    if inside.len() > MAX_RECTS {
        inside = around(&inside).into_iter().collect();
    }
    inside
}

fn win<T>(what: &str, result: windows::core::Result<T>) -> Res<T> {
    result.map_err(|e| format!("{what}: {} (0x{:08X})", e.message(), e.code().0 as u32))
}

fn ms(since: Instant) -> f64 {
    since.elapsed().as_secs_f64() * 1000.0
}

/// A performance counter reading as nanoseconds, the way Python's perf_counter_ns counts.
fn counter_ns(ticks: i64) -> i64 {
    static FREQUENCY: std::sync::OnceLock<i64> = std::sync::OnceLock::new();
    let per_second = *FREQUENCY.get_or_init(|| {
        let mut f = 0;
        let _ = unsafe { QueryPerformanceFrequency(&mut f) };
        f.max(1)
    });
    (ticks as i128 * 1_000_000_000 / per_second as i128) as i64
}

fn now_ns() -> i64 {
    let mut ticks = 0;
    let _ = unsafe { QueryPerformanceCounter(&mut ticks) };
    counter_ns(ticks)
}

/// Real pixels for the time of a call, whatever the calling thread counts in.
struct RealPixels(windows::Win32::UI::HiDpi::DPI_AWARENESS_CONTEXT);
impl RealPixels {
    fn new() -> Self {
        RealPixels(unsafe { SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) })
    }
}
impl Drop for RealPixels {
    fn drop(&mut self) {
        if !self.0 .0.is_null() {
            unsafe { SetThreadDpiAwarenessContext(self.0) };
        }
    }
}

// ---------------------------------------------------------------- comparing two pictures

/// Whether two runs of pixels show the same, the unused fourth byte aside. Written so that the compiler
/// makes vector instructions of it: the widest the function it is inlined into may use.
#[inline(always)]
fn same_pixels(a: &[u8], b: &[u8]) -> bool {
    let (a_blocks, a_rest) = a.as_chunks::<32>();
    let (b_blocks, b_rest) = b.as_chunks::<32>();
    let mut differs = 0u32;
    for (x, y) in a_blocks.iter().zip(b_blocks) {
        for i in 0..8 {
            let p = u32::from_ne_bytes([x[i * 4], x[i * 4 + 1], x[i * 4 + 2], x[i * 4 + 3]]);
            let q = u32::from_ne_bytes([y[i * 4], y[i * 4 + 1], y[i * 4 + 2], y[i * 4 + 3]]);
            differs |= p ^ q;
        }
    }
    for (x, y) in a_rest.as_chunks::<4>().0.iter().zip(b_rest.as_chunks::<4>().0) {
        differs |= u32::from_ne_bytes(*x) ^ u32::from_ne_bytes(*y);
    }
    differs & 0x00FF_FFFF == 0
}

/// Marks the TILE squares in which two pictures differ, one flag each, row by row.
#[inline(always)]
fn mark_tiles(a: &[u8], a_pitch: usize, b: &[u8], b_pitch: usize, width: usize, height: usize, marks: &mut [bool]) {
    let across = width.div_ceil(TILE);
    for y in 0..height {
        let (row_a, row_b) = (&a[y * a_pitch..][..width * 4], &b[y * b_pitch..][..width * 4]);
        let row = &mut marks[y / TILE * across..][..across];
        for (x, mark) in row.iter_mut().enumerate() {
            if !*mark {
                let (from, to) = (x * TILE * 4, ((x + 1) * TILE).min(width) * 4);
                *mark = !same_pixels(&row_a[from..to], &row_b[from..to]);
            }
        }
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn mark_tiles_avx2(a: &[u8], a_pitch: usize, b: &[u8], b_pitch: usize, w: usize, h: usize, marks: &mut [bool]) {
    mark_tiles(a, a_pitch, b, b_pitch, w, h, marks)
}

/// The rectangles in which two pictures differ, in whole TILE squares.
fn compare(a: &[u8], a_pitch: usize, b: &[u8], b_pitch: usize, width: usize, height: usize) -> Vec<Area> {
    let (across, down) = (width.div_ceil(TILE), height.div_ceil(TILE));
    let mut marks = vec![false; across * down];
    #[cfg(target_arch = "x86_64")]
    if std::arch::is_x86_feature_detected!("avx2") {
        unsafe { mark_tiles_avx2(a, a_pitch, b, b_pitch, width, height, &mut marks) };
    } else {
        mark_tiles(a, a_pitch, b, b_pitch, width, height, &mut marks);
    }
    #[cfg(not(target_arch = "x86_64"))]
    mark_tiles(a, a_pitch, b, b_pitch, width, height, &mut marks);

    let mut found: Vec<Area> = Vec::new();
    let mut open: Vec<usize> = Vec::new(); // the rectangles that reach the row above
    for row in 0..down {
        let (mut x, mut reached) = (0, Vec::new());
        while x < across {
            if !marks[row * across + x] {
                x += 1;
                continue;
            }
            let start = x;
            while x < across && marks[row * across + x] {
                x += 1;
            }
            let area = Area {
                left: (start * TILE) as i32,
                top: (row * TILE) as i32,
                right: (x * TILE).min(width) as i32,
                bottom: ((row + 1) * TILE).min(height) as i32,
            };
            // Straight under one just as wide: that one grows.
            match open.iter().find(|&&i| found[i].left == area.left && found[i].right == area.right) {
                Some(&i) => {
                    found[i].bottom = area.bottom;
                    reached.push(i);
                }
                None => {
                    found.push(area);
                    reached.push(found.len() - 1);
                }
            }
        }
        open = reached;
    }
    found
}

fn copy_areas(from: &[u8], from_pitch: usize, to: &mut [u8], to_pitch: usize, areas: &[Area]) {
    for a in areas {
        let (x, bytes) = (a.left as usize * 4, a.width() as usize * 4);
        for y in a.top as usize..a.bottom as usize {
            to[y * to_pitch + x..][..bytes].copy_from_slice(&from[y * from_pitch + x..][..bytes]);
        }
    }
}

// ---------------------------------------------------------------- the picture in the graphics card's memory

struct Gpu {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    newest: ID3D11Texture2D,
    staging: ID3D11Texture2D,
    pending: Vec<Area>, // changed in `newest`, not carried to the CPU yet
}

fn texture(device: &ID3D11Device, width: i32, height: i32, staging: bool) -> Res<ID3D11Texture2D> {
    let description = D3D11_TEXTURE2D_DESC {
        Width: width as u32,
        Height: height as u32,
        MipLevels: 1,
        ArraySize: 1,
        Format: DXGI_FORMAT_B8G8R8A8_UNORM,
        SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
        Usage: if staging { D3D11_USAGE_STAGING } else { D3D11_USAGE_DEFAULT },
        BindFlags: 0,
        CPUAccessFlags: if staging { D3D11_CPU_ACCESS_READ.0 as u32 } else { 0 },
        MiscFlags: 0,
    };
    let mut made = None;
    win("a picture in the graphics card's memory", unsafe {
        device.CreateTexture2D(&description, None, Some(&mut made))
    })?;
    made.ok_or_else(|| "no picture was made".into())
}

fn copy_on_gpu(context: &ID3D11DeviceContext, from: &ID3D11Texture2D, to: &ID3D11Texture2D, areas: &[Area]) {
    for a in areas {
        let part = D3D11_BOX {
            left: a.left as u32,
            top: a.top as u32,
            front: 0,
            right: a.right as u32,
            bottom: a.bottom as u32,
            back: 1,
        };
        unsafe { context.CopySubresourceRegion(to, 0, a.left as u32, a.top as u32, 0, from, 0, Some(&part)) };
    }
}

impl Gpu {
    fn new(adapter: Option<&IDXGIAdapter1>, width: i32, height: i32) -> Res<Gpu> {
        let (mut device, mut context) = (None, None);
        let adapter: Option<IDXGIAdapter> = match adapter {
            Some(a) => Some(win("the graphics card", a.cast())?),
            None => None,
        };
        let kind = if adapter.is_some() { D3D_DRIVER_TYPE_UNKNOWN } else { D3D_DRIVER_TYPE_HARDWARE };
        win("a Direct3D device", unsafe {
            D3D11CreateDevice(adapter.as_ref(), kind, HMODULE::default(), D3D11_CREATE_DEVICE_BGRA_SUPPORT, None,
                              D3D11_SDK_VERSION, Some(&mut device), None, Some(&mut context))
        })?;
        let (device, context) = (device.ok_or("no device")?, context.ok_or("no device context")?);
        if let Ok(shared) = context.cast::<ID3D11Multithread>() {
            let _ = unsafe { shared.SetMultithreadProtected(true) }; // WGC uses the device from its own threads
        }
        let newest = texture(&device, width, height, false)?;
        let staging = texture(&device, width, height, true)?;
        Ok(Gpu { device, context, newest, staging, pending: Vec::new() })
    }

    /// Take changed parts of `from` into the newest picture. Nothing leaves the graphics card.
    fn take(&mut self, from: &ID3D11Texture2D, areas: &[Area], width: i32, height: i32) {
        copy_on_gpu(&self.context, from, &self.newest, areas);
        self.pending.extend_from_slice(areas);
        self.pending = tidy(std::mem::take(&mut self.pending), width, height);
    }

    /// Whether the newest picture is anything but black.
    fn shows_something(&mut self, whole: Area) -> Res<bool> {
        let mut pixels = vec![0u8; whole.right as usize * whole.bottom as usize * 4];
        self.pending = vec![whole];
        self.read(&mut pixels, whole.right, whole.bottom, false, &mut Times::default())?;
        self.pending = vec![whole];
        Ok(pixels.as_chunks::<4>().0.iter().any(|p| p[..3] != [0, 0, 0]))
    }

    /// Carry the parts that changed since the last read to the CPU. With `unsure`, Windows did not say what
    /// changed: the picture is compared with the last one, and what differs is given back.
    fn read(&mut self, cpu: &mut [u8], width: i32, height: i32, unsure: bool, times: &mut Times) -> Res<Vec<Area>> {
        let pending = std::mem::take(&mut self.pending);
        if pending.is_empty() {
            return Ok(pending);
        }
        let start = Instant::now();
        copy_on_gpu(&self.context, &self.newest, &self.staging, &pending);
        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
        if let Err(e) = win("reading the picture", unsafe {
            self.context.Map(&self.staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped)) // waits for the copy above
        }) {
            self.pending = pending;
            return Err(e);
        }
        times.transfer = ms(start);
        let start = Instant::now();
        let (pitch, own) = (mapped.RowPitch as usize, width as usize * 4);
        let pixels = unsafe {
            std::slice::from_raw_parts(mapped.pData as *const u8, pitch * (height as usize - 1) + own)
        };
        let changed = if unsure {
            let found = compare(pixels, pitch, cpu, own, width as usize, height as usize);
            times.compare = ms(start);
            found
        } else {
            pending
        };
        let start = Instant::now();
        copy_areas(pixels, pitch, cpu, own, &changed);
        unsafe { self.context.Unmap(&self.staging, 0) };
        times.store = ms(start);
        Ok(changed)
    }
}

// ---------------------------------------------------------------- the three ways

/// How long the parts of one acquire took, in milliseconds.
#[derive(Default, Clone, Copy)]
struct Times {
    wait: f64,     // until Windows had a new frame
    gpu: f64,      // asking for the copies inside the graphics card
    grab: f64,     // gdi only: BitBlt
    transfer: f64, // graphics card to CPU
    compare: f64,  // only where Windows does not say what changed
    store: f64,    // the changed rows into the kept picture
}

struct News {
    areas: Vec<Area>,
    moves: Vec<(i32, i32, Area)>,
    /// How many of Windows' own frames this one stands for.
    frames: u32,
    presented_ns: i64,
    known: bool, // `areas` is Windows' word, or a comparison was made
}

struct Dxgi {
    output: IDXGIOutput1,
    duplication: Option<IDXGIOutputDuplication>,
    fresh: bool, // the next frame is a whole picture, whatever its rectangles say
    rects: Vec<RECT>,
    moves: Vec<DXGI_OUTDUPL_MOVE_RECT>,
}

struct Wgc {
    item: GraphicsCaptureItem,
    pool: Direct3D11CaptureFramePool,
    session: GraphicsCaptureSession,
    arrived: Arc<(Mutex<u64>, Condvar)>,
    token: i64,
    tells: bool, // it reports dirty regions
    fresh: bool,
}

struct Gdi {
    dc: HDC,
    bitmap: HBITMAP,
    before: HGDIOBJ,
    bits: *mut c_void,
    fresh: bool,
}

enum Way {
    Dxgi(Dxgi),
    Wgc(Wgc),
    Gdi(Gdi),
}

struct Session {
    way: Way,
    gpu: Option<Gpu>,
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    cpu: Vec<u8>,
    sequence: u64,
    presented_ns: i64,
    unsure: bool, // a change that has not been read is of unknown extent
}
// COM objects of a free-threaded device, and GDI handles, used by one thread at a time (the Mutex in Capture).
unsafe impl Send for Session {}

impl Drop for Session {
    fn drop(&mut self) {
        match &mut self.way {
            Way::Gdi(g) => unsafe {
                SelectObject(g.dc, g.before);
                let _ = DeleteObject(g.bitmap.into());
                let _ = DeleteDC(g.dc);
            },
            Way::Wgc(w) => {
                let _ = w.pool.RemoveFrameArrived(w.token);
                let _ = w.session.Close();
                let _ = w.pool.Close();
            }
            Way::Dxgi(_) => {}
        }
    }
}

/// Every monitor that is part of the desktop, with the graphics card it hangs on.
fn outputs() -> Res<Vec<(IDXGIAdapter1, IDXGIOutput, DXGI_OUTPUT_DESC)>> {
    let factory: IDXGIFactory1 = win("DXGI", unsafe { CreateDXGIFactory1() })?;
    let mut found = Vec::new();
    let mut card = 0;
    while let Ok(adapter) = unsafe { factory.EnumAdapters1(card) } {
        card += 1;
        let mut number = 0;
        while let Ok(output) = unsafe { adapter.EnumOutputs(number) } {
            number += 1;
            if let Ok(description) = unsafe { output.GetDesc() } {
                if description.AttachedToDesktop.as_bool() {
                    found.push((adapter.clone(), output, description));
                }
            }
        }
    }
    Ok(found)
}

fn area_of(r: &RECT) -> Area {
    Area { left: r.left, top: r.top, right: r.right, bottom: r.bottom }
}

fn output_at(place: Area) -> Res<(IDXGIAdapter1, IDXGIOutput, DXGI_OUTPUT_DESC)> {
    outputs()?
        .into_iter()
        .find(|(_, _, d)| area_of(&d.DesktopCoordinates) == place)
        .ok_or_else(|| format!("no monitor at {:?}", place.tuple()))
}

fn duplicate(output: &IDXGIOutput1, device: &ID3D11Device) -> Res<IDXGIOutputDuplication> {
    win("DuplicateOutput", unsafe { output.DuplicateOutput(device) })
}

fn start_wgc(item: GraphicsCaptureItem, size: windows::Graphics::SizeInt32, gpu: &Gpu) -> Res<Wgc> {
    let dxgi: IDXGIDevice = win("the device", gpu.device.cast())?;
    let device: IDirect3DDevice = win("the device", unsafe { CreateDirect3D11DeviceFromDXGIDevice(&dxgi) }
        .and_then(|d| d.cast()))?;
    let pool = win("a frame pool", Direct3D11CaptureFramePool::CreateFreeThreaded(
        &device, DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, size))?;
    let session = win("a capture session", pool.CreateCaptureSession(&item))?;
    // Each of these came with a later Windows than the rest: without it the capture works all the same.
    let _ = session.SetIsCursorCaptureEnabled(false);
    let _ = session.SetIsBorderRequired(false);
    let _ = session.SetMinUpdateInterval(windows::Foundation::TimeSpan { Duration: 10_000 }); // 1 ms: do not hold frames back
    let tells = session.SetDirtyRegionMode(GraphicsCaptureDirtyRegionMode::ReportOnly).is_ok();
    let arrived = Arc::new((Mutex::new(0u64), Condvar::new()));
    let tell = arrived.clone();
    let token = win("frame events", pool.FrameArrived(
        &TypedEventHandler::<Direct3D11CaptureFramePool, IInspectable>::new(move |_, _| {
            *tell.0.lock().unwrap() += 1;
            tell.1.notify_all();
            Ok(())
        })))?;
    win("StartCapture", session.StartCapture())?;
    Ok(Wgc { item, pool, session, arrived, token, tells, fresh: true })
}

impl Session {
    fn open(backend: &str, place: Area, window: isize) -> Res<Session> {
        let _pixels = RealPixels::new();
        let (mut width, mut height) = (place.width(), place.height());
        let (way, gpu) = match backend {
            "dxgi" => {
                let (adapter, output, description) = output_at(place)?;
                if description.Rotation != DXGI_MODE_ROTATION_IDENTITY
                    && description.Rotation != DXGI_MODE_ROTATION_UNSPECIFIED
                {
                    return Err("a rotated monitor is not read this way".into()); // its frames come unrotated
                }
                let gpu = Gpu::new(Some(&adapter), width, height)?;
                let output: IDXGIOutput1 = win("the monitor", output.cast())?;
                let duplication = duplicate(&output, &gpu.device)?;
                (Way::Dxgi(Dxgi { output, duplication: Some(duplication), fresh: true, rects: Vec::new(), moves: Vec::new() }),
                 Some(gpu))
            }
            "wgc" => {
                // The threads that call here need not have started COM themselves.
                let _ = unsafe { CoIncrementMTAUsage() };
                let make: IGraphicsCaptureItemInterop = win("Windows Graphics Capture",
                    windows::core::factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>())?;
                let (item, adapter): (GraphicsCaptureItem, _) = if window != 0 {
                    (win("that window", unsafe { make.CreateForWindow(HWND(window as *mut c_void)) })?, None)
                } else {
                    let (adapter, _, description) = output_at(place)?;
                    (win("that monitor", unsafe { make.CreateForMonitor(description.Monitor) })?, Some(adapter))
                };
                let mut size = win("the size", item.Size())?;
                if size.Width <= 0 && window != 0 {
                    size = windows::Graphics::SizeInt32 { Width: width, Height: height }; // as the caller says
                }
                (width, height) = (size.Width, size.Height);
                if width <= 0 || height <= 0 {
                    return Err("it has no size".into());
                }
                let gpu = Gpu::new(adapter.as_ref(), width, height)?;
                (Way::Wgc(start_wgc(item, size, &gpu)?), Some(gpu))
            }
            "gdi" => unsafe {
                let screen = GetDC(None);
                let dc = CreateCompatibleDC(Some(screen));
                let mut info = BITMAPINFO::default();
                info.bmiHeader = BITMAPINFOHEADER {
                    biSize: size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: width,
                    biHeight: -height,
                    biPlanes: 1,
                    biBitCount: 32,
                    ..Default::default()
                };
                let mut bits = std::ptr::null_mut();
                let bitmap = CreateDIBSection(Some(screen), &info, DIB_RGB_COLORS, &mut bits, None, 0);
                ReleaseDC(None, screen);
                let bitmap = match bitmap {
                    Ok(bitmap) if !bits.is_null() => bitmap,
                    _ => {
                        let _ = DeleteDC(dc);
                        return Err(format!("no picture of {width}x{height} could be made"));
                    }
                };
                let before = SelectObject(dc, bitmap.into());
                (Way::Gdi(Gdi { dc, bitmap, before, bits, fresh: true }), None)
            },
            other => return Err(format!("no capture called {other:?}: dxgi, wgc or gdi")),
        };
        Ok(Session {
            way, gpu, left: place.left, top: place.top, width, height,
            cpu: vec![0; width as usize * height as usize * 4],
            sequence: 0, presented_ns: 0, unsure: false,
        })
    }

    fn whole(&self) -> Area {
        Area { left: 0, top: 0, right: self.width, bottom: self.height }
    }

    /// Take in what is new, waiting for it at most `timeout`. None: nothing changed.
    fn acquire(&mut self, timeout: Duration, read: bool, times: &mut Times) -> Res<Option<News>> {
        let _pixels = RealPixels::new();
        let whole = self.whole();
        let news = match &mut self.way {
            Way::Dxgi(d) => d.next(self.gpu.as_mut().unwrap(), whole, timeout, times)?,
            Way::Wgc(w) => w.next(self.gpu.as_mut().unwrap(), whole, timeout, times)?,
            Way::Gdi(g) => g.next(&mut self.cpu, self.left, self.top, whole, timeout, times)?,
        };
        let Some(mut news) = news else {
            return Ok(None);
        };
        self.unsure |= !news.known;
        if read && self.gpu.is_some() {
            let areas = self.read(times)?;
            if !news.known {
                if areas.is_empty() {
                    return Ok(None); // a new frame that shows the same
                }
                news.areas = areas;
                news.known = true;
            }
        }
        self.sequence += 1;
        self.presented_ns = news.presented_ns;
        Ok(Some(news))
    }

    /// Bring the CPU's copy up to date. Gives the parts that were carried.
    fn read(&mut self, times: &mut Times) -> Res<Vec<Area>> {
        let Some(gpu) = self.gpu.as_mut() else {
            return Ok(Vec::new());
        };
        let areas = gpu.read(&mut self.cpu, self.width, self.height, self.unsure, times)?;
        self.unsure = false;
        Ok(areas)
    }
}

impl Dxgi {
    fn next(&mut self, gpu: &mut Gpu, whole: Area, timeout: Duration, times: &mut Times) -> Res<Option<News>> {
        let start = Instant::now();
        let (mut lost, mut early) = (0, None);
        loop {
            if self.duplication.is_none() {
                self.duplication = Some(duplicate(&self.output, &gpu.device)?);
                self.fresh = true;
            }
            let duplication = self.duplication.clone().unwrap();
            let left = timeout.saturating_sub(start.elapsed()).as_millis() as u32;
            let (mut info, mut resource) = (DXGI_OUTDUPL_FRAME_INFO::default(), None);
            match unsafe { duplication.AcquireNextFrame(left, &mut info, &mut resource) } {
                Ok(()) => {}
                Err(e) if e.code() == DXGI_ERROR_WAIT_TIMEOUT => {
                    // A session that has just begun gives its first picture within a frame or two.
                    if self.fresh && start.elapsed() < Duration::from_millis(500) {
                        std::thread::sleep(Duration::from_millis(1));
                        if let Some(news) = early.take_if(|_| start.elapsed() > Duration::from_millis(60)) {
                            // Nothing is shown anew on this monitor: the early picture is all there is.
                            if !gpu.shows_something(whole)? {
                                return Err("its first picture is empty".into());
                            }
                            self.fresh = false;
                            times.wait = ms(start);
                            return Ok(Some(news));
                        }
                        continue;
                    }
                    times.wait = ms(start);
                    return Ok(None);
                }
                // The mode changed, or another desktop (a UAC prompt, the lock screen) was in front.
                Err(e) if e.code() == DXGI_ERROR_ACCESS_LOST && lost < 3 => {
                    lost += 1;
                    self.duplication = None;
                    continue;
                }
                Err(e) => {
                    self.duplication = None;
                    return win("AcquireNextFrame", Err(e));
                }
            }
            if info.LastPresentTime == 0 && !self.fresh {
                let _ = unsafe { duplication.ReleaseFrame() }; // only the pointer moved
                continue;
            }
            times.wait = ms(start);
            let copying = Instant::now();
            let taken = self.take(gpu, &duplication, whole, &info, resource);
            let _ = unsafe { duplication.ReleaseFrame() };
            times.gpu = ms(copying);
            let news = taken?;
            if info.LastPresentTime == 0 {
                // A new session's first frame, from before anything was shown to it: it can be black (seen on a
                // second monitor). A shown one is waited for.
                self.fresh = true;
                early = Some(news);
                continue;
            }
            if news.areas.is_empty() {
                continue; // presented again, unchanged
            }
            return Ok(Some(news));
        }
    }

    fn take(&mut self, gpu: &mut Gpu, duplication: &IDXGIOutputDuplication, whole: Area,
            info: &DXGI_OUTDUPL_FRAME_INFO, resource: Option<IDXGIResource>) -> Res<News> {
        let frame: ID3D11Texture2D = win("the frame", resource.ok_or("no frame")?.cast())?;
        let (mut areas, mut moves, mut known) = (vec![whole], Vec::new(), true);
        if !self.fresh {
            let need = info.TotalMetadataBufferSize as usize;
            if need == 0 {
                known = false; // presented, and nothing said about where
            } else {
                self.moves.resize(need / size_of::<DXGI_OUTDUPL_MOVE_RECT>() + 1, Default::default());
                self.rects.resize(need / size_of::<RECT>() + 1, RECT::default());
                let (mut moved, mut dirty) = (0u32, 0u32);
                win("the moved parts", unsafe {
                    duplication.GetFrameMoveRects((self.moves.len() * size_of::<DXGI_OUTDUPL_MOVE_RECT>()) as u32,
                                                  self.moves.as_mut_ptr(), &mut moved)
                })?;
                win("the changed parts", unsafe {
                    duplication.GetFrameDirtyRects((self.rects.len() * size_of::<RECT>()) as u32,
                                                   self.rects.as_mut_ptr(), &mut dirty)
                })?;
                areas.clear();
                for m in &self.moves[..moved as usize / size_of::<DXGI_OUTDUPL_MOVE_RECT>()] {
                    let to = area_of(&m.DestinationRect);
                    moves.push((m.SourcePoint.x, m.SourcePoint.y, to));
                    areas.push(to); // the frame holds the result: what was moved is copied from where it is now
                }
                areas.extend(self.rects[..dirty as usize / size_of::<RECT>()].iter().map(area_of));
                areas = tidy(areas, whole.right, whole.bottom);
            }
        }
        gpu.take(&frame, &areas, whole.right, whole.bottom);
        self.fresh = false;
        let presented_ns = if info.LastPresentTime != 0 { counter_ns(info.LastPresentTime) } else { now_ns() };
        Ok(News { areas, moves, frames: info.AccumulatedFrames.max(1), presented_ns, known })
    }
}

impl Wgc {
    fn next(&mut self, gpu: &mut Gpu, whole: Area, timeout: Duration, times: &mut Times) -> Res<Option<News>> {
        let start = Instant::now();
        let timeout = if self.fresh { timeout.max(Duration::from_millis(500)) } else { timeout };
        loop {
            let seen = *self.arrived.0.lock().unwrap();
            // The newest of the waiting frames; what the ones before it changed counts too.
            let (mut newest, mut areas, mut frames, mut known) = (None, Vec::new(), 0, self.tells && !self.fresh);
            while let Ok(frame) = self.pool.TryGetNextFrame() {
                frames += 1;
                if known {
                    match frame.DirtyRegions() {
                        Ok(regions) => areas.extend(regions.into_iter().map(|r| Area {
                            left: r.X, top: r.Y, right: r.X + r.Width, bottom: r.Y + r.Height,
                        })),
                        Err(_) => known = false,
                    }
                }
                if let Some(old) = newest.replace(frame) {
                    let _ = windows::Graphics::Capture::Direct3D11CaptureFrame::Close(&old);
                }
            }
            if let Some(frame) = newest {
                times.wait = ms(start);
                let copying = Instant::now();
                let size = win("the size", self.item.Size())?;
                if (size.Width, size.Height) != (whole.right, whole.bottom) {
                    return Err("its size has changed".into()); // the caller opens a new session
                }
                let access: IDirect3DDxgiInterfaceAccess = win("the frame", frame.Surface().and_then(|s| s.cast()))?;
                let picture: ID3D11Texture2D = win("the frame", unsafe { access.GetInterface() })?;
                let first = std::mem::replace(&mut self.fresh, false);
                areas = if known { tidy(areas, whole.right, whole.bottom) } else { vec![whole] };
                gpu.take(&picture, &areas, whole.right, whole.bottom);
                let presented_ns = frame.SystemRelativeTime().map(|t| t.Duration * 100).unwrap_or_else(|_| now_ns());
                let _ = frame.Close();
                times.gpu = ms(copying);
                if areas.is_empty() {
                    continue;
                }
                return Ok(Some(News { areas, moves: Vec::new(), frames, presented_ns, known: known || first }));
            }
            let left = timeout.saturating_sub(start.elapsed());
            if left.is_zero() {
                times.wait = ms(start);
                return Ok(None);
            }
            let count = self.arrived.0.lock().unwrap();
            drop(self.arrived.1.wait_timeout_while(count, left, |count| *count == seen));
        }
    }
}

impl Gdi {
    fn next(&mut self, cpu: &mut [u8], left: i32, top: i32, whole: Area, timeout: Duration, times: &mut Times)
            -> Res<Option<News>> {
        let start = Instant::now();
        loop {
            // It is not told of changes: it looks again until something differs.
            let grabbing = Instant::now();
            let taken_ns = now_ns();
            let done = unsafe {
                let screen = GetDC(None);
                let done = BitBlt(self.dc, 0, 0, whole.right, whole.bottom, Some(screen), left, top, SRCCOPY);
                let _ = GdiFlush();
                ReleaseDC(None, screen);
                done
            };
            win("BitBlt", done)?;
            times.grab = ms(grabbing);
            let pitch = whole.right as usize * 4;
            let pixels = unsafe { std::slice::from_raw_parts(self.bits as *const u8, pitch * whole.bottom as usize) };
            let comparing = Instant::now();
            let areas = if std::mem::replace(&mut self.fresh, false) {
                vec![whole]
            } else {
                compare(pixels, pitch, cpu, pitch, whole.right as usize, whole.bottom as usize)
            };
            times.compare = ms(comparing);
            if !areas.is_empty() {
                let storing = Instant::now();
                copy_areas(pixels, pitch, cpu, pitch, &areas);
                times.store = ms(storing);
                times.wait = (ms(start) - times.grab - times.compare - times.store).max(0.0);
                return Ok(Some(News { areas, moves: Vec::new(), frames: 1, presented_ns: taken_ns, known: true }));
            }
            if start.elapsed() >= timeout {
                times.wait = ms(start);
                return Ok(None);
            }
        }
    }
}

// ---------------------------------------------------------------- for Python

/// An open capture of one monitor: Capture("dxgi", (0, 0, 1920, 1080)). With `window` (its handle; wgc only),
/// of that window.
#[pyclass]
struct Capture {
    session: Mutex<Option<Session>>,
    backend: String,
    newest: AtomicU64,
}

impl Capture {
    fn with<T: Send>(&self, py: Python<'_>, work: impl FnOnce(&mut Session) -> Res<T> + Send) -> PyResult<T> {
        py.detach(|| {
            let mut held = self.session.lock().unwrap_or_else(|e| e.into_inner());
            work(held.as_mut().ok_or("the capture is closed")?)
        })
        .map_err(PyOSError::new_err)
    }
}

#[pymethods]
impl Capture {
    #[new]
    #[pyo3(signature = (backend, place, window=0))]
    fn new(py: Python<'_>, backend: String, place: (i32, i32, i32, i32), window: isize) -> PyResult<Self> {
        let place = Area { left: place.0, top: place.1, right: place.2, bottom: place.3 };
        if window == 0 && !(1..=16384).contains(&place.width()) || window == 0 && !(1..=16384).contains(&place.height()) {
            return Err(PyValueError::new_err("place is (left, top, right, bottom)"));
        }
        if window != 0 && backend != "wgc" {
            return Err(PyValueError::new_err("only wgc captures a window"));
        }
        let session = py.detach(|| Session::open(&backend, place, window)).map_err(PyOSError::new_err)?;
        Ok(Capture { session: Mutex::new(Some(session)), backend, newest: AtomicU64::new(0) })
    }

    #[getter]
    fn backend(&self) -> &str {
        &self.backend
    }

    /// The number of the newest picture taken in: it moves only when something changed.
    #[getter]
    fn sequence(&self) -> u64 {
        self.newest.load(Ordering::Relaxed)
    }

    #[getter]
    fn size(&self, py: Python<'_>) -> PyResult<(i32, i32)> {
        self.with(py, |s| Ok((s.width, s.height)))
    }

    /// Whether Windows tells this session what changed.
    #[getter]
    fn has_metadata(&self, py: Python<'_>) -> PyResult<bool> {
        self.with(py, |s| Ok(match &s.way {
            Way::Dxgi(_) => true,
            Way::Wgc(w) => w.tells,
            Way::Gdi(_) => false,
        }))
    }

    /// Take in what changed since the last call, waiting for a change at most `timeout_ms`. None when nothing
    /// did. Else a dict: sequence, rects (what changed), moves ((from x, from y, to)), known (rects can be
    /// trusted: they are Windows' word or a comparison), frames (Windows' own frames it stands for),
    /// presented_ns, acquired_ns, and how long each part took, in ms. With read=False the picture stays in
    /// the graphics card's memory (dxgi, wgc).
    #[pyo3(signature = (timeout_ms=0, read=true))]
    fn acquire<'py>(&self, py: Python<'py>, timeout_ms: u64, read: bool) -> PyResult<Option<Bound<'py, PyDict>>> {
        let (news, times, sequence, total) = self.with(py, |s| {
            let (start, mut times) = (Instant::now(), Times::default());
            let news = s.acquire(Duration::from_millis(timeout_ms), read, &mut times)?;
            Ok((news, times, s.sequence, ms(start)))
        })?;
        let Some(news) = news else {
            return Ok(None);
        };
        self.newest.store(sequence, Ordering::Relaxed);
        let out = PyDict::new(py);
        out.set_item("sequence", sequence)?;
        out.set_item("rects", news.areas.iter().map(Area::tuple).collect::<Vec<_>>())?;
        out.set_item("moves", news.moves.iter().map(|(x, y, to)| (*x, *y, to.tuple())).collect::<Vec<_>>())?;
        out.set_item("known", news.known)?;
        out.set_item("frames", news.frames)?;
        out.set_item("presented_ns", news.presented_ns)?;
        out.set_item("acquired_ns", now_ns())?;
        for (name, value) in [("wait_ms", times.wait), ("gpu_ms", times.gpu), ("grab_ms", times.grab),
                              ("transfer_ms", times.transfer), ("compare_ms", times.compare),
                              ("store_ms", times.store), ("total_ms", total)] {
            out.set_item(name, value)?;
        }
        Ok(Some(out))
    }

    /// The newest picture's pixels, or those of a part of it, (left, top, right, bottom): bytes, four a pixel.
    /// What has changed since the last read is carried from the graphics card first.
    #[pyo3(signature = (part=None))]
    fn pixels<'py>(&self, py: Python<'py>, part: Option<(i32, i32, i32, i32)>) -> PyResult<Bound<'py, PyBytes>> {
        let area = self.with(py, |s| {
            s.read(&mut Times::default())?;
            let area = part.map_or(s.whole(), |p| Area { left: p.0, top: p.1, right: p.2, bottom: p.3 });
            area.cut(s.width, s.height).filter(|a| *a == area)
                .ok_or_else(|| format!("{:?} is not inside the picture", area.tuple()))
        })?;
        let row = area.width() as usize * 4;
        PyBytes::new_with(py, row * area.height() as usize, |to| {
            self.with(py, |s| {
                let from = s.width as usize * 4;
                if row == from {
                    to.copy_from_slice(&s.cpu[area.top as usize * from..area.bottom as usize * from]);
                } else {
                    for (y, line) in to.chunks_exact_mut(row).enumerate() {
                        let at = (area.top as usize + y) * from + area.left as usize * 4;
                        line.copy_from_slice(&s.cpu[at..at + row]);
                    }
                }
                Ok(())
            })
        })
    }

    /// Bring the whole picture from the graphics card again, changed or not, and say how long it took (ms):
    /// for measuring. 0 for gdi, whose picture never is there.
    fn transfer_all(&self, py: Python<'_>) -> PyResult<f64> {
        self.with(py, |s| {
            let (whole, mut times) = (s.whole(), Times::default());
            if let Some(gpu) = s.gpu.as_mut() {
                gpu.pending = vec![whole];
            }
            s.read(&mut times)?;
            Ok(times.transfer)
        })
    }

    fn close(&self, py: Python<'_>) {
        py.detach(|| drop(self.session.lock().unwrap_or_else(|e| e.into_inner()).take()));
    }
}

/// The rectangles in which two pictures of the same size differ: bytes, four a pixel.
#[pyfunction]
fn changed_rects(py: Python<'_>, a: &[u8], b: &[u8], width: usize, height: usize) -> PyResult<Vec<(i32, i32, i32, i32)>> {
    if width == 0 || height == 0 || a.len() != width * height * 4 || b.len() != a.len() {
        return Err(PyValueError::new_err("two pictures of width x height x 4 bytes"));
    }
    Ok(py.detach(|| compare(a, width * 4, b, width * 4, width, height)).iter().map(Area::tuple).collect())
}

/// The monitors of the desktop: name, place, primary, rotated, and the graphics card each hangs on.
#[pyfunction]
fn monitors<'py>(py: Python<'py>) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let found = {
        let _pixels = RealPixels::new();
        outputs().map_err(PyOSError::new_err)?
    };
    let text = |name: &[u16]| String::from_utf16_lossy(&name[..name.iter().position(|&c| c == 0).unwrap_or(name.len())]);
    found
        .iter()
        .map(|(adapter, _, d)| {
            let place = area_of(&d.DesktopCoordinates);
            let out = PyDict::new(py);
            out.set_item("name", text(&d.DeviceName))?;
            out.set_item("place", place.tuple())?;
            out.set_item("primary", place.left == 0 && place.top == 0)?;
            out.set_item("rotated", d.Rotation.0 > DXGI_MODE_ROTATION_IDENTITY.0)?;
            out.set_item("adapter", unsafe { adapter.GetDesc1() }.map(|a| text(&a.Description)).unwrap_or_default())?;
            Ok(out)
        })
        .collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Capture>()?;
    m.add_function(wrap_pyfunction!(changed_rects, m)?)?;
    m.add_function(wrap_pyfunction!(monitors, m)?)?;
    Ok(())
}

