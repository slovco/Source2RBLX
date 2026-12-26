"""Desktop window for the exporter."""
import json
import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk

from .bundle import Exporter, Options
from .vfs import find_steam_games

SETTINGS = os.path.join(os.path.expanduser("~"), ".source2rbx.json")


class App:
    def __init__(self, root):
        self.root = root
        self.queue = queue.Queue()
        self.busy = False
        root.title("Source2RBX map exporter")
        root.geometry("760x680")
        root.minsize(640, 560)
        saved = self.load_settings()
        pad = {"padx": 10, "pady": 4}

        box = ttk.LabelFrame(root, text="1. Map (.bsp, .vmf or a Garry's Mod .gma addon)")
        box.pack(fill="x", **pad)
        self.map_path = tk.StringVar()
        ttk.Entry(box, textvariable=self.map_path).pack(side="left", fill="x", expand=True, padx=6, pady=6)
        ttk.Button(box, text="Browse", command=self.pick_map).pack(side="left", padx=6)

        box = ttk.LabelFrame(root, text="2. Where the textures and models come from")
        box.pack(fill="both", **pad)
        self.games = find_steam_games()
        self.game_list = tk.Listbox(box, selectmode="multiple", height=6, exportselection=False)
        for name, _ in self.games:
            self.game_list.insert("end", name)
        self.game_list.pack(fill="x", padx=6, pady=(6, 2))
        for i, (_, folder) in enumerate(self.games):
            if folder in saved.get("games", []):
                self.game_list.selection_set(i)
        hint = "Select every game the map uses. GMod maps often need Counter-Strike: Source too." if self.games else \
            "No Source games found through Steam. Add the game folder yourself."
        ttk.Label(box, text=hint).pack(anchor="w", padx=6)
        line = ttk.Frame(box)
        line.pack(fill="x", padx=6, pady=6)
        self.extra = tk.Listbox(line, height=3)
        self.extra.pack(side="left", fill="x", expand=True)
        for path in saved.get("extra", []):
            if os.path.exists(path):
                self.extra.insert("end", path)
        buttons = ttk.Frame(line)
        buttons.pack(side="left", padx=(6, 0))
        ttk.Button(buttons, text="Add folder", command=self.add_folder).pack(fill="x")
        ttk.Button(buttons, text="Add .vpk / .gma", command=self.add_file).pack(fill="x")
        ttk.Button(buttons, text="Remove", command=self.remove).pack(fill="x")

        box = ttk.LabelFrame(root, text="3. Options")
        box.pack(fill="x", **pad)
        line = ttk.Frame(box)
        line.pack(fill="x", padx=6, pady=4)
        self.scale = tk.StringVar(value=str(saved.get("scale", Options.scale)))
        self.size = tk.StringVar(value=str(saved.get("texture_size", Options.texture_size)))
        self.tolerance = tk.StringVar(value=str(saved.get("tolerance", Options.collision_tolerance)))
        for text, var, values in (("Studs per unit", self.scale, None), ("Max texture", self.size, (256, 512, 1024)),
                                  ("Collision tolerance (studs)", self.tolerance, None)):
            ttk.Label(line, text=text).pack(side="left")
            if values:
                ttk.Combobox(line, textvariable=var, values=values, width=6, state="readonly").pack(side="left", padx=(4, 14))
            else:
                ttk.Entry(line, textvariable=var, width=7).pack(side="left", padx=(4, 14))
        line = ttk.Frame(box)
        line.pack(fill="x", padx=6, pady=(0, 6))
        self.flags = {}
        for key, text in (("colliders", "Collision"), ("clips", "Player clips"), ("props", "Props"), ("lights", "Lights"),
                          ("water", "Water"), ("normals", "Normal maps"), ("sky", "3D skybox (distant scenery)")):
            var = tk.BooleanVar(value=True)
            self.flags[key] = var
            ttk.Checkbutton(line, text=text, variable=var).pack(side="left", padx=(0, 10))

        line = ttk.Frame(root)
        line.pack(fill="x", **pad)
        self.go = ttk.Button(line, text="Export", command=self.start)
        self.go.pack(side="left")
        self.bar = ttk.Progressbar(line, maximum=1.0)
        self.bar.pack(side="left", fill="x", expand=True, padx=10)

        line = ttk.Frame(root)
        line.pack(fill="both", expand=True, **pad)
        self.text = tk.Text(line, height=10, state="disabled", wrap="word")
        scroll = ttk.Scrollbar(line, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        root.after(100, self.poll)

    @staticmethod
    def load_settings():
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_settings(self):
        data = {"games": self.selected_games(), "extra": list(self.extra.get(0, "end")), "scale": self.scale.get(),
                "texture_size": self.size.get(), "tolerance": self.tolerance.get()}
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except OSError:
            pass

    def selected_games(self):
        return [self.games[i][1] for i in self.game_list.curselection()]

    def pick_map(self):
        path = filedialog.askopenfilename(filetypes=[("Source maps", "*.bsp *.vmf *.gma"), ("All files", "*.*")])
        if path:
            self.map_path.set(path)
            self.select_gmod(path)

    def select_gmod(self, path):
        """Workshop maps always need Garry's Mod itself."""
        low = path.replace("\\", "/").lower()
        if low.endswith(".gma") or "garrysmod" in low or "/content/4000/" in low:
            for i, (_, folder) in enumerate(self.games):
                if os.path.basename(folder).lower() == "garrysmod":
                    self.game_list.selection_set(i)

    def add_folder(self):
        path = filedialog.askdirectory()
        if path:
            self.extra.insert("end", path)

    def add_file(self):
        for path in filedialog.askopenfilenames(filetypes=[("Source content", "*.vpk *.gma")]):
            self.extra.insert("end", path)

    def remove(self):
        for i in reversed(self.extra.curselection()):
            self.extra.delete(i)

    def write(self, line):
        self.text.configure(state="normal")
        self.text.insert("end", line + "\n")
        self.text.configure(state="disabled")
        self.text.see("end")

    def poll(self):
        while not self.queue.empty():
            kind, value = self.queue.get()
            if kind == "log":
                self.write(value)
            elif kind == "progress":
                self.bar["value"] = value
            else:
                self.busy = False
                self.go.configure(state="normal")
                if value:
                    messagebox.showerror("Export failed", value)
        self.root.after(100, self.poll)

    def start(self):
        if self.busy:
            return
        source = self.map_path.get().strip().strip('"')
        if not os.path.isfile(source):
            messagebox.showwarning("Source2RBX", "Choose a map first.")
            return
        options = Options()
        try:
            options.scale = float(self.scale.get().replace(",", "."))
            options.collision_tolerance = float(self.tolerance.get().replace(",", "."))
            options.texture_size = int(self.size.get())
            if not 0.005 <= options.scale <= 1 or not 0 <= options.collision_tolerance <= 5:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Source2RBX", "Scale must be 0.005 to 1 and tolerance 0 to 5.")
            return
        for key in ("colliders", "clips", "props", "lights", "water", "normals"):
            setattr(options, key, self.flags[key].get())
        options.sky = "scale" if self.flags["sky"].get() else "skip"
        self.select_gmod(source)
        if not self.selected_games() and not self.extra.size() and not messagebox.askyesno(
                "Source2RBX", "No game is selected, so most textures and models will be missing. Export anyway?"):
            return
        out = filedialog.asksaveasfilename(defaultextension=".s2r", filetypes=[("Source2RBX bundle", "*.s2r")],
                                           initialfile=os.path.splitext(os.path.basename(source))[0] + ".s2r")
        if not out:
            return
        self.save_settings()
        content = self.selected_games() + list(self.extra.get(0, "end"))
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self.busy = True
        self.go.configure(state="disabled")
        threading.Thread(target=self.work, args=(options, source, content, out), daemon=True).start()

    def work(self, options, source, content, out):
        error = None
        try:
            Exporter(options, lambda s: self.queue.put(("log", s)), lambda f: self.queue.put(("progress", f))).run(
                source, content, out)
        except (ValueError, OSError) as err:
            error = str(err)
        except Exception:
            self.queue.put(("log", traceback.format_exc()))
            error = "Something unexpected went wrong. The details are in the log."
        self.queue.put(("done", error))


def run():
    root = tk.Tk()
    App(root)
    root.mainloop()
