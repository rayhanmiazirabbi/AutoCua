"""A small window to start, look at and end: tools_app.py TITLE [ask]. With `ask` it asks before it closes."""
import sys
import tkinter
from tkinter import messagebox

root = tkinter.Tk()
root.title(sys.argv[1])
root.geometry("360x200+60+60")
root.configure(bg="#ff0000")
if "ask" in sys.argv:
    root.protocol("WM_DELETE_WINDOW", lambda: messagebox.askyesno("Unsaved", "Save changes?") and None)
root.after(60_000, root.destroy)
root.mainloop()
