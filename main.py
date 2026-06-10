"""
FILESEARCH PRO - MINIMAL BLACK AND WHITE DESKTOP SEARCH ENGINE
ENTRY POINT
"""
import sys
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk

from engine import Indexer, SearchEngine, fmt_size, fmt_date, fmt_datetime, file_icon, open_file, open_folder


# ── Theme ─────────────────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

BG_DARK   = "#000000"
BG_PANEL  = "#111111"
BG_ROW    = "#080808"
BG_HOVER  = "#1f1f1f"
BG_SEL    = "#ffffff"
FG_PRI    = "#ffffff"
FG_SEC    = "#b3b3b3"
FG_ACC    = "#ffffff"
BORDER    = "#2a2a2a"

FONT_MONO = ("SF Mono", 12) if sys.platform == "darwin" else ("Consolas", 12)
FONT_BODY = ("SF Pro Display", 13) if sys.platform == "darwin" else ("Segoe UI", 13)
FONT_BOLD = ("SF Pro Display", 13, "bold") if sys.platform == "darwin" else ("Segoe UI", 13, "bold")
FONT_LG   = ("SF Pro Display", 18, "bold") if sys.platform == "darwin" else ("Segoe UI", 18, "bold")
FONT_SM   = ("SF Pro Display", 11) if sys.platform == "darwin" else ("Segoe UI", 11)


class Sidebar:
    """Builds the left sidebar and exposes key widgets on the app instance."""
    def __init__(self, app):
        self.app = app
        self._build()

    def _build(self):
        sb = ctk.CTkFrame(self.app.root, fg_color=BG_PANEL, corner_radius=0, width=220)
        sb.grid(row=0, column=0, sticky="nsew")
        sb.grid_propagate(False)

        logo = ctk.CTkLabel(sb, text="FILESEARCH PRO",
                            font=ctk.CTkFont("SF Pro Display" if sys.platform=="darwin" else "Segoe UI", 15, "bold"),
                            text_color=FG_PRI)
        logo.pack(pady=(20, 6), padx=16, anchor="w")

        ctk.CTkLabel(sb, text="MINIMAL BLACK AND WHITE SEARCH",
                     font=ctk.CTkFont(size=10), text_color=FG_SEC).pack(padx=16, anchor="w")

        ctk.CTkLabel(sb, text="PDF AND POWERPOINT TEXT SEARCH INCLUDED",
                 font=ctk.CTkFont(size=10), text_color=FG_SEC).pack(padx=16, pady=(0, 4), anchor="w")

        self._sep(sb)

        ctk.CTkLabel(sb, text="INDEX DIRECTORY", font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=FG_SEC).pack(padx=16, pady=(12,4), anchor="w")

        self.app._folder_var = tk.StringVar(value="NO FOLDER SELECTED")
        folder_lbl = ctk.CTkLabel(sb, textvariable=self.app._folder_var,
                                   font=ctk.CTkFont(size=11), text_color=FG_ACC,
                                   wraplength=190, justify="left")
        folder_lbl.pack(padx=16, pady=(0,8), anchor="w")

        ctk.CTkButton(sb, text="CHOOSE FOLDER",
                      command=self.app._choose_folder,
                      fg_color=BG_HOVER, hover_color="#2d2d2d",
                  text_color=FG_PRI, corner_radius=8, height=32
                      ).pack(padx=16, pady=2, fill="x")

        ctk.CTkButton(sb, text="BUILD INDEX",
                      command=self.app._rebuild_index,
                  fg_color=FG_ACC, hover_color="#e5e5e5",
                  text_color=BG_DARK, corner_radius=8, height=32
                      ).pack(padx=16, pady=2, fill="x")

        ctk.CTkButton(sb, text="INCREMENTAL UPDATE",
                      command=self.app._incremental_update,
                      fg_color=BG_HOVER, hover_color="#2d2d2d",
                      text_color=FG_PRI, corner_radius=8, height=32
                      ).pack(padx=16, pady=2, fill="x")

        ctk.CTkButton(sb, text="CANCEL",
                      command=self.app._cancel_index,
                      fg_color="#1a1a1a", hover_color="#2b2b2b",
                  text_color=FG_PRI, corner_radius=8, height=32
                      ).pack(padx=16, pady=2, fill="x")

        self._sep(sb)

        ctk.CTkLabel(sb, text="QUICK FILTERS", font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=FG_SEC).pack(padx=16, pady=(12,6), anchor="w")

        # build filter chips frame and attach to app
        frame = ctk.CTkFrame(sb, fg_color="transparent")
        frame.pack(padx=12, fill="x")
        filters = [
            ("ALL",      ""),
            ("PDFS",     "type:pdf"),
            ("DOCS",     "type:docx"),
            ("IMAGES",   "type:png"),
            ("CODE",     "type:py"),
            ("FOLDERS",  "folder:"),
        ]
        self.app._filter_btns = {}
        for label, query in filters:
            btn = ctk.CTkButton(
                frame,
                text=label,
                width=80,
                height=26,
                corner_radius=13,
                fg_color=BG_HOVER,
                hover_color=BG_SEL,
                text_color=FG_PRI,
                font=ctk.CTkFont(size=11),
                command=lambda q=query, l=label: self.app._apply_filter(q, l)
            )
            btn.pack(side="left", padx=2, pady=2)
            self.app._filter_btns[label] = btn

        self._sep(sb)

        ctk.CTkLabel(sb, text="INDEX STATS", font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=FG_SEC).pack(padx=16, pady=(12,6), anchor="w")

        self.app._stat_files  = tk.StringVar(value="FILES: -")
        self.app._stat_folds  = tk.StringVar(value="FOLDERS: -")
        self.app._stat_size   = tk.StringVar(value="SIZE: -")
        self.app._stat_scan   = tk.StringVar(value="LAST SCAN: -")

        for var in (self.app._stat_files, self.app._stat_folds, self.app._stat_size, self.app._stat_scan):
            ctk.CTkLabel(sb, textvariable=var,
                         font=ctk.CTkFont(size=11), text_color=FG_SEC,
                         anchor="w").pack(padx=16, pady=1, anchor="w")

    @staticmethod
    def _sep(parent):
        ctk.CTkLabel(parent, text="--------------------------------", text_color=FG_SEC,
                     font=ctk.CTkFont(size=10)).pack(fill="x", padx=12, pady=6)


class MainPanel:
    """Builds the main panel (search bar + results) and attaches widgets to the app."""
    def __init__(self, app):
        self.app = app
        self._build()

    def _build(self):
        main = ctk.CTkFrame(self.app.root, fg_color=BG_DARK, corner_radius=0)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        # Search bar
        bar = ctk.CTkFrame(main, fg_color=BG_PANEL, corner_radius=12, height=60)
        bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        bar.grid_propagate(False)
        bar.columnconfigure(1, weight=1)

        ctk.CTkLabel(bar, text="SEARCH", font=ctk.CTkFont(size=12, weight="bold"), text_color=FG_SEC,
                 width=64).grid(row=0, column=0, padx=(12,0), pady=8)

        self.app._search_var = tk.StringVar()
        self.app._search_entry = ctk.CTkEntry(
            bar,
            textvariable=self.app._search_var,
            placeholder_text="SEARCH FILES, PDFS, POWERPOINTS, CONTENT, TYPE:PDF, SIZE>10MB, MODIFIED>2024-01-01",
            font=ctk.CTkFont(size=15),
            fg_color="transparent",
            border_width=0,
            text_color=FG_PRI,
        )
        self.app._search_entry.grid(row=0, column=1, sticky="ew", padx=8, pady=8)
        self.app._search_entry.bind("<KeyRelease>", self.app._on_search_change)
        self.app._search_entry.bind("<Return>",     lambda e: self.app._do_search())
        self.app._search_entry.bind("<Escape>",     self.app._clear_search)
        self.app._search_entry.focus()

        ctk.CTkButton(bar, text="CLEAR", width=64, height=32,
                      fg_color="transparent", hover_color=BG_HOVER,
                      text_color=FG_SEC, command=self.app._clear_search
                      ).grid(row=0, column=2, padx=(0,8))

        self.app._result_count_var = tk.StringVar(value="")
        ctk.CTkLabel(bar, textvariable=self.app._result_count_var,
                     font=ctk.CTkFont(size=11), text_color=FG_SEC,
                     width=80).grid(row=0, column=3, padx=(0,12))

        # Results area
        outer = ctk.CTkFrame(main, fg_color=BG_PANEL, corner_radius=12)
        outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 8))
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        headers = [(" ", 34), ("Name", 240), ("Type", 60),
                   ("Size", 80), ("Modified", 110), ("Path", 300)]
        hdr_frame = ctk.CTkFrame(outer, fg_color=BG_DARK, corner_radius=0, height=30)
        hdr_frame.grid(row=0, column=0, sticky="ew")
        hdr_frame.grid_propagate(False)

        x = 0
        self.app._col_widths = [w for _, w in headers]
        for label, w in headers:
            ctk.CTkLabel(hdr_frame, text=label.upper(),
                         font=ctk.CTkFont(size=10, weight="bold"),
                         text_color=FG_SEC,
                         width=w, anchor="w"
                         ).place(x=x+8, y=6)
            x += w

        self.app._result_frame = ctk.CTkScrollableFrame(
            outer, fg_color="transparent", corner_radius=0)
        self.app._result_frame.grid(row=1, column=0, sticky="nsew")
        self.app._result_frame.columnconfigure(0, weight=1)

        # Context menu
        self.app._ctx_menu = tk.Menu(self.app.root, tearoff=0,
                                  bg=BG_PANEL, fg=FG_PRI,
                                  activebackground=FG_ACC, activeforeground=BG_DARK,
                                  bd=0, font=FONT_BODY)
        self.app._ctx_menu.add_command(label="OPEN FILE",              command=self.app._ctx_open)
        self.app._ctx_menu.add_command(label="OPEN CONTAINING FOLDER", command=self.app._ctx_open_folder)
        self.app._ctx_menu.add_separator()
        self.app._ctx_menu.add_command(label="COPY PATH",              command=self.app._ctx_copy_path)
        self.app._ctx_target_row = None


class StatusBar:
    """Builds bottom status bar and progress bar."""
    def __init__(self, app):
        self.app = app
        self._build()

    def _build(self):
        bar = ctk.CTkFrame(self.app.root, fg_color=BG_PANEL, corner_radius=0, height=28)
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        bar.grid_propagate(False)

        self.app._status_var = tk.StringVar(value="READY - TYPE TO SEARCH")
        ctk.CTkLabel(bar, textvariable=self.app._status_var,
                     font=ctk.CTkFont(size=11), text_color=FG_SEC,
                     anchor="w").pack(side="left", padx=16)

        self.app._progress_bar = ctk.CTkProgressBar(bar, width=150, height=6,
                                                  fg_color=BG_HOVER,
                                                  progress_color=FG_ACC)
        self.app._progress_bar.pack(side="right", padx=16, pady=6)
        self.app._progress_bar.set(0)
        self.app._progress_bar.pack_forget()

class SpotlightApp:
    def __init__(self):
        self.indexer = Indexer()
        self.engine  = SearchEngine()
        self._results = []
        self._search_after = None
        self._index_thread = None
        self._selected_row = -1
        self._build_window()

    def _build_window(self):
        self.root = ctk.CTk()
        self.root.title("FILESEARCH PRO")
        self.root.geometry("1100x700")
        self.root.minsize(800, 500)
        self.root.configure(fg_color=BG_DARK)

        # Layout grid
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)

        # Build UI sections via dedicated classes for easier modification
        Sidebar(self)
        MainPanel(self)
        StatusBar(self)
        self._refresh_stats()



    def _apply_filter(self, query_text, label):
        for l, b in self._filter_btns.items():
            selected = l == label
            b.configure(
                fg_color=BG_SEL if selected else BG_HOVER,
                text_color=BG_DARK if selected else FG_PRI,
            )
        if query_text:
            self._search_var.set(query_text)
            self._search_entry.icursor("end")
        else:
            self._search_var.set("")
        self._on_search_change()


    def _choose_folder(self):
        path = filedialog.askdirectory(title="Select Folder to Index")
        if path:
            self._folder_var.set(path)

    def _rebuild_index(self):
        folder = self._folder_var.get()
        if not folder or folder == "NO FOLDER SELECTED":
            messagebox.showwarning("NO FOLDER", "PLEASE CHOOSE A FOLDER FIRST.")
            return
        
        # Check folder accessibility
        is_accessible, error_msg = self.indexer.check_folder_accessible(folder)
        if not is_accessible:
            messagebox.showerror("FOLDER NOT ACCESSIBLE", error_msg)
            return
        
        self._set_status("INDEXING", 0)
        self._progress_bar.pack(side="right", padx=16, pady=6)
        self._progress_bar.set(0)
        self.indexer.rebuild(
            folder,
            on_progress=self._cb_progress,
            on_done=self._cb_done,
            on_error=self._cb_error,
        )

    def _incremental_update(self):
        folder = self._folder_var.get()
        if not folder or folder == "NO FOLDER SELECTED":
            messagebox.showwarning("NO FOLDER", "PLEASE CHOOSE A FOLDER FIRST.")
            return
        
        # Check folder accessibility
        is_accessible, error_msg = self.indexer.check_folder_accessible(folder)
        if not is_accessible:
            messagebox.showerror("FOLDER NOT ACCESSIBLE", error_msg)
            return
        
        self._set_status("UPDATING INDEX", 0)
        self._progress_bar.pack(side="right", padx=16, pady=6)
        self.indexer.incremental_update(
            folder,
            on_progress=self._cb_progress,
            on_done=self._cb_done,
        )

    def _cancel_index(self):
        self.indexer.cancel()
        self._set_status("INDEXING CANCELLED")
        self._progress_bar.pack_forget()

    def _cb_progress(self, msg: str, pct: int):
        self.root.after(0, lambda: self._set_status(msg, pct))
        self.root.after(0, lambda: self._progress_bar.set(pct / 100))

    def _cb_done(self, stats: dict):
        def _update():
            self._progress_bar.pack_forget()
            self._refresh_stats(stats)
            files = stats.get("files", 0)
            warning = stats.get("warning", "")
            msg = f"INDEX COMPLETE - {files:,} FILES INDEXED - {stats.get('last_scan_time','')}"
            if warning:
                msg += f" (WARNING: {warning})"
            self._set_status(msg)
        self.root.after(0, _update)

    def _cb_error(self, err: str):
        def _update():
            self._progress_bar.pack_forget()
            self._set_status(f"ERROR - {err}")
        self.root.after(0, _update)

    def _on_search_change(self, event=None):
        if self._search_after:
            self.root.after_cancel(self._search_after)
        self._search_after = self.root.after(200, self._do_search)

    def _do_search(self):
        query = self._search_var.get().strip()
        if not query:
            self._clear_results()
            return
        results = self.engine.search(query)
        self._results = results
        self._render_results(results, query)

    def _clear_search(self, event=None):
        self._search_var.set("")
        self._clear_results()
        for b in self._filter_btns.values():
            b.configure(fg_color=BG_HOVER, text_color=FG_PRI)

    def _clear_results(self):
        self._results = []
        for w in self._result_frame.winfo_children():
            w.destroy()
        self._result_count_var.set("")
        self._set_status("READY - TYPE TO SEARCH")

    def _render_results(self, results, query):
        for w in self._result_frame.winfo_children():
            w.destroy()

        count = len(results)
        self._result_count_var.set(f"{count:,} RESULT{'S' if count!=1 else ''}")
        plural = 's' if count != 1 else ''
        self._set_status(f'FOUND {count:,} RESULT{plural.upper()} FOR "{query}"')

        if not results:
            ctk.CTkLabel(self._result_frame,
                         text="NO RESULTS FOUND.",
                         font=ctk.CTkFont(size=14),
                         text_color=FG_SEC).pack(pady=40)
            return

        widths = self._col_widths

        for i, row in enumerate(results):
            self._render_row(i, row, widths)

    def _render_row(self, idx: int, row: dict, widths):
        bg = BG_ROW if idx % 2 == 0 else BG_PANEL

        frame = ctk.CTkFrame(self._result_frame, fg_color=bg,
                              corner_radius=4, height=32)
        frame.pack(fill="x", pady=1, padx=4)
        frame.pack_propagate(False)

        icon = file_icon(row)
        name = row.get("name", "").upper()
        ext  = (row.get("extension") or "").lstrip(".").upper()
        size = fmt_size(row.get("size_bytes"))
        mdate = fmt_date(row.get("modified_ts"))
        path  = os.path.dirname(row.get("full_path", "")).upper()

        cols = [icon, name, ext.upper(), size, mdate, path]
        x = 0
        for val, w in zip(cols, widths):
            anchor = "w"
            clr    = FG_PRI if val not in (ext, size, mdate, path) else FG_SEC
            if val == name:
                clr = FG_PRI
            ctk.CTkLabel(frame, text=str(val),
                         font=ctk.CTkFont(size=12),
                         text_color=clr,
                         width=w - 8,
                         anchor=anchor
                         ).place(x=x+8, y=7)
            x += w

        def enter(e, f=frame):
            f.configure(fg_color=BG_HOVER)

        def leave(e, f=frame, orig=bg):
            f.configure(fg_color=orig)

        frame.bind("<Enter>",        enter)
        frame.bind("<Leave>",        leave)
        frame.bind("<Double-Button-1>", lambda e, r=row: open_file(r["full_path"]))
        frame.bind("<Button-2>",        lambda e, r=row: self._show_context(e, r))
        frame.bind("<Button-3>",        lambda e, r=row: self._show_context(e, r))

        for child in frame.winfo_children():
            child.bind("<Enter>",         enter)
            child.bind("<Leave>",         leave)
            child.bind("<Double-Button-1>", lambda e, r=row: open_file(r["full_path"]))
            child.bind("<Button-2>",        lambda e, r=row: self._show_context(e, r))
            child.bind("<Button-3>",        lambda e, r=row: self._show_context(e, r))

    def _show_context(self, event, row):
        self._ctx_target_row = row
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    def _ctx_open(self):
        if self._ctx_target_row:
            open_file(self._ctx_target_row["full_path"])

    def _ctx_open_folder(self):
        if self._ctx_target_row:
            open_folder(self._ctx_target_row["full_path"])

    def _ctx_copy_path(self):
        if self._ctx_target_row:
            path = self._ctx_target_row["full_path"]
            self.root.clipboard_clear()
            self.root.clipboard_append(path)
            self._set_status(f"COPIED - {path.upper()}")

    def _set_status(self, msg: str, pct: int = None):
        self._status_var.set(msg.upper())
        if pct is not None:
            self._progress_bar.set(pct / 100)

    def _refresh_stats(self, stats=None):
        if stats is None:
            stats = self.indexer.get_stats()
        self._stat_files.set(f"FILES: {stats.get('files', 0):,}")
        self._stat_folds.set(f"FOLDERS: {stats.get('folders', 0):,}")
        self._stat_size.set( f"SIZE: {fmt_size(stats.get('size', 0)).upper()}")
        self._stat_scan.set( f"LAST SCAN: {str(stats.get('last_scan_time', '-')).upper()}")
        root = stats.get("root", "")
        if root:
            short = "…" + root[-22:] if len(root) > 25 else root
            self._folder_var.set(short.upper())

    @staticmethod
    def _sep(parent):
        ctk.CTkFrame(parent, fg_color=BORDER, height=1
                     ).pack(fill="x", padx=12, pady=8)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = SpotlightApp()
    app.run()
