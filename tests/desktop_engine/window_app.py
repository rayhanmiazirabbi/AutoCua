"""A disposable app for the tests: one titled window. `window_app.py TITLE [X Y] [--child]`."""
import subprocess
import sys
import tkinter

args = [a for a in sys.argv[1:] if a != "--child"]
if "--child" in sys.argv:
    subprocess.Popen([sys.executable, __file__, args[0] + "-child"])
root = tkinter.Tk()
root.title(args[0])
place = f"+{args[1]}+{args[2]}" if len(args) > 2 else ""
root.geometry("420x260" + place)
colour = ["white"]


def flip(_event=None):
    colour[0] = "black" if colour[0] == "white" else "white"
    root.configure(bg=colour[0])


root.bind("<Button-1>", flip)
if place:
    # As an app that restores a saved place: shown first (maximized there), then put at it.
    root.after(700, lambda: (root.state("normal"), root.geometry("420x260" + place)))
root.after(60000, root.destroy)          # never outlives a test run for long
root.mainloop()
