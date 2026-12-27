"""Read and resize the actual X11 window through the guest's libX11."""

import ctypes as c
import struct
import zlib


class Attributes(c.Structure):
    _fields_ = [(name, c.c_int) for name in ("x", "y", "width", "height", "border_width", "depth")] + [
        ("visual", c.c_void_p), ("root", c.c_ulong), ("window_class", c.c_int), ("bit_gravity", c.c_int),
        ("win_gravity", c.c_int), ("backing_store", c.c_int), ("backing_planes", c.c_ulong),
        ("backing_pixel", c.c_ulong), ("save_under", c.c_int), ("colormap", c.c_ulong),
        ("map_installed", c.c_int), ("map_state", c.c_int), ("all_event_masks", c.c_long),
        ("your_event_mask", c.c_long), ("do_not_propagate_mask", c.c_long),
        ("override_redirect", c.c_int), ("screen", c.c_void_p),
    ]


class Display:
    def __init__(self, address):
        x = self.x = c.CDLL("libX11.so.6")
        dpy, win, number = c.c_void_p, c.c_ulong, c.c_uint
        signatures = {
            "XOpenDisplay": ([c.c_char_p], dpy), "XCloseDisplay": ([dpy], c.c_int),
            "XDefaultRootWindow": ([dpy], win), "XFree": ([c.c_void_p], c.c_int),
            "XQueryTree": ([dpy, win, c.POINTER(win), c.POINTER(win),
                             c.POINTER(c.POINTER(win)), c.POINTER(number)], c.c_int),
            "XFetchName": ([dpy, win, c.POINTER(c.c_void_p)], c.c_int),
            "XGetWindowAttributes": ([dpy, win, c.POINTER(Attributes)], c.c_int),
            "XResizeWindow": ([dpy, win, number, number], c.c_int),
            "XSync": ([dpy, c.c_int], c.c_int),
            "XGetImage": ([dpy, win, c.c_int, c.c_int, number, number, c.c_ulong, c.c_int], c.c_void_p),
            "XGetPixel": ([c.c_void_p, c.c_int, c.c_int], c.c_ulong),
            "XDestroyImage": ([c.c_void_p], c.c_int),
        }
        for name, (arguments, result) in signatures.items():
            fn = getattr(x, name)
            fn.argtypes, fn.restype = arguments, result
        self.connection = x.XOpenDisplay(address.encode("ascii"))
        if not self.connection:
            raise OSError("Private X11 display is not accepting an authenticated connection")

    def close(self):
        self.x.XCloseDisplay(self.connection)

    def find(self, title):
        x, dpy = self.x, self.connection
        root, parent, count = c.c_ulong(), c.c_ulong(), c.c_uint()
        windows = c.POINTER(c.c_ulong)()
        if not x.XQueryTree(dpy, x.XDefaultRootWindow(dpy), c.byref(root), c.byref(parent),
                            c.byref(windows), c.byref(count)):
            raise RuntimeError("Cannot query the X11 root window")
        try:
            for index in range(count.value):
                window = windows[index]
                name = c.c_void_p()
                if x.XFetchName(dpy, window, c.byref(name)) and name.value:
                    try:
                        if c.string_at(name).decode(errors="replace") == title:
                            return window
                    finally:
                        x.XFree(name)
        finally:
            if windows:
                x.XFree(windows)
        return None

    def dimensions(self, window):
        attributes = Attributes()
        if self.x.XGetWindowAttributes(self.connection, window, c.byref(attributes)) and attributes.map_state == 2:
            return attributes.width, attributes.height
        return None

    def resize(self, window, width, height):
        self.x.XResizeWindow(self.connection, window, width, height)
        self.x.XSync(self.connection, 0)

    def pixels(self, window, width, height):
        x, dpy = self.x, self.connection
        image = x.XGetImage(dpy, window, 0, 0, width, height, c.c_ulong(-1).value, 2)
        if not image:
            raise RuntimeError("The mapped X11 window did not return pixels")
        try:
            read = x.XGetPixel
            pixels = [read(image, column, row) & 0xFFFFFF for row in range(height) for column in range(width)]
        finally:
            x.XDestroyImage(image)
        return pixels


def png(pixels, width, height):
    """Encode RGB values read from the X server as a PNG artifact."""
    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    rows = (b"\0" + b"".join(pixel.to_bytes(3, "big") for pixel in pixels[start:start + width])
            for start in range(0, len(pixels), width))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
