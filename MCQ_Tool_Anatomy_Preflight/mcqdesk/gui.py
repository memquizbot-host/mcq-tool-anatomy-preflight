from __future__ import annotations

from collections import Counter
from datetime import datetime
from math import ceil
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import ImageTk

from .bank import labels_in
from .book import book_image
from .domain import Position, Reason, Status
from .pdf_layout import PasswordRequired
from .proof import Evidence, Outcome, VERIFIED, display_outcome, polarity_description
from .store import Project
from .worker import Runner
from .workflow import ProjectData, amend_decision, configure, correct_question, import_sources, save_outline

PAGE_SIZE = 100
INK = "#172533"
MUTED = "#506275"
TEAL = "#10676c"
PAPER = "#f4f6fa"


def fixture_folder():
    here = Path(__file__).resolve().parent
    local = here / "fixtures"
    return local if local.exists() else here.parent / "tests" / "fixtures"


def point_text(point):
    return f"{point.page}.{point.line_rank}" if point else ""


def read_point(text):
    text = text.strip()
    if not text:
        return None
    parts = text.split(".")
    if len(parts) != 2:
        raise ValueError("Use physical page and reading line, for example 10.2.")
    return Position(*(int(part) for part in parts))


def clear(tree):
    children = tree.get_children()
    if children:
        tree.delete(*children)


def display_into(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0", tk.END)
    widget.insert("1.0", text)
    widget.configure(state="disabled")


def scrolled_tree(parent, columns=(), headings=(), *, is_tree=False):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=columns, show="tree headings" if is_tree else "headings", selectmode="browse")
    for column, title, width in zip(columns, headings, (100, 185, 330, 200)):
        tree.heading(column, text=title)
        tree.column(column, width=width, stretch=True, minwidth=70)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    return frame, tree


def scrolled_text(parent, height=12):
    frame = ttk.Frame(parent)
    text = tk.Text(frame, height=height, wrap="word", font=("Segoe UI", 11), padx=12, pady=10,
                   relief="flat", background="white", foreground=INK, state="disabled", highlightthickness=0)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    text.pack(fill="both", expand=True)
    return frame, text


class Form(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.grab_set()
        self.resizable(True, True)
        self.body = ttk.Frame(self, padding=16)
        self.body.pack(fill="both", expand=True)
        self.controls = ttk.Frame(self, padding=(16, 0, 16, 16))
        self.controls.pack(fill="x")
        ttk.Button(self.controls, text="Cancel", command=self.destroy).pack(side="right")
        self.values = {}

    def entry(self, name, label, value="", *, choices=None, height=0):
        ttk.Label(self.body, text=label).pack(anchor="w", pady=(6, 2))
        if height:
            widget = tk.Text(self.body, height=height, width=64, wrap="word", font=("Segoe UI", 10))
            widget.insert("1.0", value)
        elif choices is not None:
            widget = ttk.Combobox(self.body, values=choices, state="readonly", width=63)
            widget.set(value)
        else:
            widget = ttk.Entry(self.body, width=64)
            widget.insert(0, value)
        widget.pack(fill="x")
        self.values[name] = (widget, height)
        return widget

    def get(self, name):
        widget, height = self.values[name]
        return widget.get("1.0", "end-1c") if height else widget.get()

    def action(self, label, callback):
        def act():
            try:
                callback()
            except (ValueError, OSError, RuntimeError) as error:
                messagebox.showerror("Review the input", str(error), parent=self)
                return
            self.destroy()
        ttk.Button(self.controls, text=label, style="Accent.TButton", command=act).pack(side="right", padx=7)


class Viewer(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.physical_page = 1
        self.scale = 1.15
        self.span = None
        self.photo = None
        toolbar = ttk.Frame(self, padding=(6, 4))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Previous", command=lambda: self.go(self.physical_page - 1)).pack(side="left")
        ttk.Button(toolbar, text="Next", command=lambda: self.go(self.physical_page + 1)).pack(side="left", padx=(3, 12))
        ttk.Label(toolbar, text="PDF page").pack(side="left")
        self.number = ttk.Entry(toolbar, width=6)
        self.number.pack(side="left", padx=5)
        self.number.bind("<Return>", lambda _: self.go(self.number.get()))
        self.total = ttk.Label(toolbar, text="")
        self.total.pack(side="left")
        for label, factor in (("Zoom out", .85), ("Zoom in", 1.18)):
            ttk.Button(toolbar, text=label, command=lambda f=factor: self.zoom(f)).pack(side="right", padx=2)
        self.canvas = tk.Canvas(self, background="#dce3ea", highlightthickness=0)
        vertical = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        horizontal = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        self.canvas.pack(side="left", expand=True, fill="both")
        self.canvas.bind("<MouseWheel>", lambda event: self.canvas.yview_scroll(-int(event.delta / 120), "units"))
        self.canvas.bind("<Button-4>", lambda _: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind("<Button-5>", lambda _: self.canvas.yview_scroll(1, "units"))

    def zoom(self, factor):
        self.scale = min(3.2, max(.5, self.scale * factor))
        self.go(self.physical_page, self.span)

    def go(self, number, span=None):
        if not self.app.data:
            return
        try:
            number = max(1, min(len(self.app.data.book.pages), int(number)))
        except (ValueError, TypeError):
            self.app.note.set("Enter a physical page number.")
            return
        self.physical_page, self.span = number, span
        self.number.delete(0, tk.END)
        self.number.insert(0, str(number))
        self.total.configure(text=f"of {len(self.app.data.book.pages):,}")
        try:
            source = self.app.data.snapshot.documents[0]
            path = self.app.project.book_path(source, verify=False)
            image = book_image(path, number, scale=self.scale, password=self.app.book_password)
        except PasswordRequired:
            password = simpledialog.askstring("Unlock textbook", "PDF password", show="*", parent=self.app.root)
            if password:
                self.app.book_password = password
                try:
                    image = book_image(path, number, scale=self.scale, password=password)
                except (OSError, ValueError) as error:
                    self.app.note.set(str(error))
                    return
            else:
                return
        except (OSError, ValueError) as error:
            self.app.note.set(str(error))
            return
        self.photo = ImageTk.PhotoImage(image, master=self)
        self.canvas.delete("all")
        margin = 12
        width, height = image.size
        self.canvas.create_image(margin, margin, image=self.photo, anchor="nw")
        self.canvas.configure(scrollregion=(0, 0, width + margin * 2, height + margin * 2))
        if span and span.position.page == number:
            x0, y0, x1, y1 = span.bbox
            self.canvas.create_rectangle(x0 * width + margin - 2, y0 * height + margin - 2,
                                         x1 * width + margin + 2, y1 * height + margin + 2,
                                         fill="#f6bd51", stipple="gray50", outline="#ab670e", width=2, tags="anchor")
            self.canvas.yview_moveto(max(0, y0 - .14))
            self.canvas.xview_moveto(max(0, x0 - .14))
        else:
            self.canvas.yview_moveto(0)
            self.canvas.xview_moveto(0)


class App:
    def __init__(self, root, project_dir=None):
        self.root = root
        root.title("Book-grounded MCQ Desktop")
        root.minsize(950, 640)
        root.geometry("1280x820")
        self.project = None
        self.data = None
        self.evidence = None
        self.questions = {}
        self.outcomes = {}
        self.book_password = None
        self.runner = None
        self.closing = False
        self.busy = False
        self.tasks = Queue()
        self.bank_page = self.review_page = 0
        self.note = tk.StringVar(value="Create or open a project to import a textbook and question bank.")
        self.project_label = tk.StringVar(value="No project open")
        self.engine_label = tk.StringVar(value="Local analysis")
        self.progress = tk.DoubleVar(value=0)
        self.counts = tk.StringVar()
        self.style()
        self.layout()
        root.protocol("WM_DELETE_WINDOW", self.close)
        if project_dir:
            self.attach(Project(project_dir))
        root.after(190, self.tick)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), foreground=INK, background=PAPER)
        style.configure("TButton", padding=(10, 6), background="#e7edf3")
        style.map("TButton", background=[("active", "#d6e4ee")])
        style.configure("Accent.TButton", background=TEAL, foreground="white")
        style.map("Accent.TButton", background=[("active", "#0d5156"), ("disabled", "#aabcc1")])
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 20), foreground=INK)
        style.configure("Meta.TLabel", foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Treeview", rowheight=27, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=("Segoe UI Semibold", 10))
        style.map("Treeview", background=[("selected", "#c8e7e6")], foreground=[("selected", INK)])
        style.configure("Horizontal.TProgressbar", background="#2b8b88", troughcolor="#e0e8ef")
        style.configure("TNotebook.Tab", padding=(17, 8))
        self.root.configure(background=PAPER)

    def layout(self):
        shell = ttk.Frame(self.root, padding=(16, 12))
        shell.pack(fill="both", expand=True)
        header = ttk.Frame(shell)
        header.pack(fill="x", pady=(0, 7))
        ttk.Label(header, text="Book-grounded MCQ Desktop", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, textvariable=self.project_label, style="Meta.TLabel").pack(side="left")
        ttk.Label(header, textvariable=self.engine_label, style="Meta.TLabel").pack(side="right")
        actions = ttk.Frame(shell)
        actions.pack(fill="x", pady=(4, 8))
        for label, action in (("New project", self.new_project), ("Open project", self.open_project),
                              ("Import sources", self.import_dialog), ("Local model pack", self.choose_pack),
                              ("Groq verification", lambda: self.choose_pack(groq=True)),
                              ("Run sample", self.demo_dialog)):
            ttk.Button(actions, text=label, command=action).pack(side="left", padx=(0, 4))
        self.export_button = ttk.Button(actions, text="Export", command=self.export_dialog, state="disabled")
        self.export_button.pack(side="right")
        self.tabs = ttk.Notebook(shell)
        self.tabs.pack(fill="both", expand=True)
        self.map_tab, self.bank_tab, self.review_tab = (ttk.Frame(self.tabs, padding=7) for _ in range(3))
        for tab, name in ((self.map_tab, "Book map"), (self.bank_tab, "Bank preview"), (self.review_tab, "Analysis and review")):
            self.tabs.add(tab, text=name)
        self.build_map()
        self.build_bank()
        self.build_review()
        status = ttk.Frame(shell, padding=(0, 8, 0, 1))
        status.pack(fill="x")
        ttk.Label(status, textvariable=self.note, wraplength=900).pack(side="left", fill="x", expand=True)
        ttk.Progressbar(status, variable=self.progress, maximum=100, length=216).pack(side="right")

    def build_map(self):
        pane = ttk.Panedwindow(self.map_tab, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane, padding=4)
        self.map_viewer = Viewer(pane, self)
        pane.add(left, weight=2)
        pane.add(self.map_viewer, weight=3)
        nav = ttk.Frame(left)
        nav.pack(fill="x", pady=(0, 4))
        ttk.Button(nav, text="Add section", command=lambda: self.outline_dialog(True)).pack(side="left")
        ttk.Button(nav, text="Edit or confirm", command=self.outline_dialog).pack(side="left", padx=4)
        frame, self.outline_tree = scrolled_tree(left, ("range",), ("Physical range",), is_tree=True)
        self.outline_tree.heading("#0", text="Textbook outline")
        self.outline_tree.column("#0", width=260, minwidth=130)
        frame.pack(fill="both", expand=True)
        detail, self.outline_detail = scrolled_text(left, height=6)
        detail.pack(fill="x", pady=(5, 0))
        self.outline_tree.bind("<<TreeviewSelect>>", self.select_outline)

    def build_bank(self):
        pane = ttk.Panedwindow(self.bank_tab, orient="horizontal")
        pane.pack(fill="both", expand=True)
        listing = ttk.Frame(pane, padding=4)
        detail = ttk.Frame(pane, padding=4)
        pane.add(listing, weight=1)
        pane.add(detail, weight=1)
        buttons = ttk.Frame(listing)
        buttons.pack(fill="x", pady=(0, 4))
        self.bank_range = tk.StringVar()
        self.pager(buttons, "bank", self.bank_range)
        ttk.Button(buttons, text="Correct occurrence", command=self.edit_question_dialog).pack(side="right")
        frame, self.bank_tree = scrolled_tree(listing, ("number", "labels", "stem"), ("Original", "Exam", "Question or fragment"))
        self.bank_tree.column("number", width=72, stretch=False)
        frame.pack(fill="both", expand=True)
        frame, self.bank_detail = scrolled_text(detail, height=18)
        frame.pack(fill="both", expand=True)
        self.bank_tree.bind("<<TreeviewSelect>>", self.select_bank)

    def build_review(self):
        toolbar = ttk.Frame(self.review_tab)
        toolbar.pack(fill="x", pady=(0, 5))
        self.start_button = ttk.Button(toolbar, text="Start or resume", style="Accent.TButton", command=self.start)
        self.start_button.pack(side="left")
        ttk.Button(toolbar, text="Pause", command=self.pause).pack(side="left", padx=4)
        ttk.Label(toolbar, textvariable=self.counts).pack(side="left", padx=8)
        filter_bar = ttk.Frame(self.review_tab)
        filter_bar.pack(fill="x")
        self.filters = {}
        for label, entries in (("Status", ["All", *[status.label for status in Status]]),
                               ("Chapter", ["All"]), ("Issue", ["All", *[r.value for r in Reason]]),
                               ("Quality", ["All", "high", "medium", "low", "unassessed"]), ("Exam", ["All"])):
            holder = ttk.Frame(filter_bar)
            holder.pack(side="left", fill="x", expand=True, padx=(0, 5))
            ttk.Label(holder, text=label, style="Meta.TLabel").pack(anchor="w")
            box = ttk.Combobox(holder, values=entries, state="readonly", width=15)
            box.set("All")
            box.pack(fill="x")
            box.bind("<<ComboboxSelected>>", lambda _: self.reset_review_filter())
            self.filters[label] = box
        pane = ttk.Panedwindow(self.review_tab, orient="horizontal")
        pane.pack(fill="both", expand=True, pady=(7, 0))
        left = ttk.Frame(pane, padding=(0, 0, 5, 0))
        right = ttk.Panedwindow(pane, orient="vertical")
        pane.add(left, weight=2)
        pane.add(right, weight=3)
        nav = ttk.Frame(left)
        nav.pack(fill="x", pady=(0, 4))
        self.review_range = tk.StringVar()
        self.pager(nav, "review", self.review_range)
        ttk.Button(nav, text="Review decision", command=self.review_dialog).pack(side="right")
        frame, self.review_tree = scrolled_tree(left, ("state", "page", "stem"), ("Status", "PDF", "Question"))
        self.review_tree.column("state", width=140, stretch=False)
        self.review_tree.column("page", width=57, stretch=False)
        frame.pack(fill="both", expand=True)
        self.review_tree.bind("<<TreeviewSelect>>", self.select_review)
        top = ttk.Frame(right)
        holder = ttk.Frame(top)
        holder.pack(fill="x")
        ttk.Label(holder, text="Evidence").pack(side="left", padx=(4, 6))
        self.ref_picker = ttk.Combobox(holder, state="readonly")
        self.ref_picker.pack(side="left", fill="x", expand=True)
        self.ref_picker.bind("<<ComboboxSelected>>", self.jump_reference)
        frame, self.review_detail = scrolled_text(top, height=7)
        frame.pack(fill="both", expand=True, pady=(4, 0))
        self.review_viewer = Viewer(right, self)
        right.add(top, weight=1)
        right.add(self.review_viewer, weight=3)
        self.ref_ids = []

    def pager(self, holder, name, label):
        for text, movement in (("‹", -1), ("›", 1)):
            ttk.Button(holder, text=text, width=2, command=lambda m=movement: self.move_page(name, m)).pack(side="left", padx=2)
        ttk.Label(holder, textvariable=label, style="Meta.TLabel").pack(side="left", padx=6)

    def move_page(self, name, movement):
        page = f"{name}_page"
        setattr(self, page, max(0, getattr(self, page) + movement))
        getattr(self, f"render_{name}")()

    def attach(self, project):
        if self.busy or self.runner:
            raise ValueError("Finish or pause the active operation before opening another project.")
        if self.project is None or project.root != self.project.root:
            self.book_password = None
        self.project = project
        self.bank_page = self.review_page = 0
        self.reload()
        self.note.set("Project opened." if self.data else "Project created. Import a textbook and question bank.")

    def new_project(self):
        parent = filedialog.askdirectory(parent=self.root, title="Choose the folder that will contain the project")
        if not parent:
            return
        name = simpledialog.askstring("Create project", "Project folder name", initialvalue="MCQ Project", parent=self.root)
        if name:
            if name in {".", ".."} or Path(name).name != name or any(c in name for c in '<>:"/\\|?*'):
                self.note.set("Enter a valid folder name.")
                return
            self.safe(lambda: self.attach(Project(Path(parent) / name, create=True)))

    def open_project(self):
        folder = filedialog.askdirectory(parent=self.root, title="Open an existing project folder")
        if folder:
            self.safe(lambda: self.attach(Project(Path(folder))))

    def safe(self, action):
        try:
            action()
        except (ValueError, OSError, RuntimeError) as error:
            self.note.set(str(error))

    def run_task(self, text, function, success, failure=None):
        if self.busy:
            raise ValueError("Another operation is running.")
        self.busy = True
        self.note.set(text)
        def work():
            try:
                result = function()
            except (ValueError, OSError, RuntimeError) as error:
                self.tasks.put(("failure", (error, failure)))
            except Exception as error:
                self.tasks.put(("failure", (RuntimeError(f"Operation failed ({type(error).__name__})."), failure)))
            else:
                self.tasks.put(("success", (success, result)))
        Thread(target=work, daemon=True).start()

    def import_dialog(self):
        if not self.project or self.runner or self.busy:
            self.note.set("Open a project and finish any active analysis before importing.")
            return
        dialog = Form(self.root, "Import textbook and question files")
        selected_book = tk.StringVar(value="Choose one textbook PDF")
        paths = []
        book = [None]
        def pick_book():
            name = filedialog.askopenfilename(parent=dialog, title="Choose the textbook", filetypes=[("Book PDF", "*.pdf")])
            if name:
                book[0] = Path(name)
                selected_book.set(book[0].name)
        ttk.Button(dialog.body, text="Choose textbook", command=pick_book).pack(anchor="w")
        ttk.Label(dialog.body, textvariable=selected_book).pack(anchor="w", pady=(0, 8))
        ttk.Label(dialog.body, text="Question files in import order").pack(anchor="w")
        listbox = tk.Listbox(dialog.body, height=7, width=64)
        listbox.pack(fill="x")
        row = ttk.Frame(dialog.body)
        row.pack(fill="x", pady=4)
        def add():
            new = filedialog.askopenfilenames(parent=dialog, title="Choose question files",
                                              filetypes=[("Question bank", "*.pdf *.txt *.json")])
            for name in new:
                paths.append(Path(name))
                listbox.insert("end", Path(name).name)
        def move(delta=None):
            indices = listbox.curselection()
            if not indices:
                return
            index = indices[0]
            if delta is None:
                paths.pop(index)
            elif 0 <= index + delta < len(paths):
                next_index = index + delta
                paths[index], paths[next_index] = paths[next_index], paths[index]
                index = next_index
            listbox.delete(0, "end")
            for path in paths:
                listbox.insert("end", path.name)
            listbox.selection_set(index)
        for label, callback in (("Add files", add), ("Move up", lambda: move(-1)), ("Move down", lambda: move(1)),
                                ("Remove", move)):
            ttk.Button(row, text=label, command=callback).pack(side="left", padx=3)
        def submit():
            if not book[0] or not paths:
                raise ValueError("Choose the book and at least one bank file.")
            self.import_paths(book[0], list(paths))
        dialog.action("Import", submit)

    def import_paths(self, book, banks, *, demo=False, book_password=None, bank_passwords=None):
        project = self.project
        bank_passwords = bank_passwords or {}
        def action():
            result = import_sources(project, book, banks, book_password=book_password, bank_passwords=bank_passwords,
                                    on_progress=lambda label: self.tasks.put(("progress", label)))
            return configure(project, demo=True) if demo else result
        def success(_):
            self.book_password = book_password
            self.reload()
            self.tabs.select(self.map_tab)
            self.map_viewer.go(1)
            self.note.set("Imported. Review the book map and question preview before analysis.")
        def failure(error):
            if not isinstance(error, PasswordRequired):
                self.note.set(str(error))
                return
            password = simpledialog.askstring("Unlock PDF", str(error), show="*", parent=self.root)
            if not password:
                self.note.set(str(error))
                return
            identified = next((path for path in banks if str(error).startswith(path.name + ":")), None)
            if identified:
                bank_passwords[str(identified)] = password
            else:
                book_password_local = password
                self.import_paths(book, banks, demo=demo, book_password=book_password_local, bank_passwords=bank_passwords)
                return
            self.import_paths(book, banks, demo=demo, book_password=book_password, bank_passwords=bank_passwords)
        self.run_task("Importing sources", action, success, failure)

    def demo_dialog(self):
        parent = filedialog.askdirectory(parent=self.root, title="Choose where to create a synthetic sample project")
        if not parent:
            return
        def action():
            from tempfile import mkdtemp
            project = Project(Path(mkdtemp(prefix="MCQ sample ", dir=parent)), create=True)
            self.attach(project)
            fixtures = fixture_folder()
            self.import_paths(fixtures / "synthetic_book.pdf", [fixtures / "split_bank.pdf", fixtures / "split_bank.txt"], demo=True)
        self.safe(action)

    def choose_pack(self, *, groq=False):
        if not self.project or self.runner or self.busy:
            self.note.set("Open a project and pause analysis to choose a model pack.")
            return
        manifest = filedialog.askopenfilename(parent=self.root, title="Select local model pack manifest",
                                              filetypes=[("Model pack manifest", "*.json")])
        if not manifest:
            return
        if groq and not messagebox.askyesno("Enable Groq verification",
                "Groq will receive the question, choices and selected textbook excerpts for each item. "
                "Review uses openai/gpt-oss-120b and requires GROQ_API_KEY in the app environment.", parent=self.root):
            return

        def select(password):
            def success(_):
                self.book_password = password
                self.reload()
                self.note.set("Groq verification enabled with local retrieval." if groq else "Offline model pack verified.")

            def failure(error):
                if isinstance(error, PasswordRequired):
                    value = simpledialog.askstring("Unlock textbook", str(error), show="*", parent=self.root)
                    if value:
                        select(value)
                        return
                self.note.set(str(error))

            self.run_task("Verifying local pack checksums", lambda: configure(
                self.project, manifest=Path(manifest), groq=groq, book_password=password), success, failure)

        select(self.book_password)

    def reload(self):
        self.data, self.evidence, self.questions, self.outcomes = None, None, {}, {}
        if self.project:
            snapshot = self.project.snapshot()
            self.project_label.set(f"{self.project.root.name}  ·  Revision {snapshot.revision}")
            if {"book", "bank", "outline"} <= snapshot.artifacts.keys():
                self.data = ProjectData.load(snapshot)
                if snapshot.documents:
                    self.project.book_path(snapshot.documents[0])
                self.evidence = Evidence(self.data.book)
                self.questions = {question.id: question for question in self.data.questions}
                self.outcomes = {id: Outcome.load(snapshot.outcomes.get(id)) for id in self.questions}
                setting = self.data.settings
                self.engine_label.set("Synthetic sample" if setting.get("demo") else "Groq with local retrieval" if setting.get("groq")
                                      else "Verified offline pack" if setting.get("manifest")
                                      else "Local loopback provider" if setting.get("ports") else "Choose an offline model pack")
        self.export_button.configure(state="normal" if self.data else "disabled")
        clear(self.outline_tree)
        display_into(self.outline_detail, "")
        display_into(self.bank_detail, "")
        display_into(self.review_detail, "")
        if self.data:
            for node in sorted(self.data.outline, key=lambda item: item.sequence):
                self._insert_node(node)
            self.filters["Chapter"].configure(values=["All", *dict.fromkeys(node.title for node in self.data.outline)])
            self.filters["Exam"].configure(values=["All", *dict.fromkeys(label for q in self.questions.values() for label in q.labels)])
            for box in self.filters.values():
                if box.get() not in box.cget("values"):
                    box.set("All")
        self.render_bank()
        self.render_review()

    def _insert_node(self, node):
        if self.outline_tree.exists(node.id):
            return
        if node.parent_id and not self.outline_tree.exists(node.parent_id):
            parent = next((item for item in self.data.outline if item.id == node.parent_id), None)
            if parent:
                self._insert_node(parent)
        interval = f"{point_text(node.start)} to {point_text(node.end)}" if node.start and node.end else "Unresolved"
        self.outline_tree.insert(node.parent_id or "", "end", iid=node.id, text=node.title, values=(interval,), open=True)

    def select_outline(self, _=None):
        choice = self.outline_tree.selection()
        if not choice or not self.data:
            return
        node = next(node for node in self.data.outline if node.id == choice[0])
        state = "Confirmed" if node.reviewed else "Review required"
        boundary = f"{point_text(node.start)} through {point_text(node.end)} (end excluded)" if node.start else "Unresolved"
        contents = [node.title, f"{state} · {node.source} · {node.confidence}", f"Physical range {boundary}",
                    f"Body heading {node.actual_heading or 'Unresolved'}", f"Printed hint {node.printed_hint or 'Unavailable'}", node.issue]
        display_into(self.outline_detail, "\n".join(filter(None, contents)))
        if node.start:
            spans = self.data.book.pages[node.start.page - 1].spans
            line = next((line for line in spans if line.position == node.start), None)
            self.map_viewer.go(node.start.page, line)

    def outline_dialog(self, new=False):
        if not self.data:
            return
        selection = self.outline_tree.selection()
        node = None if new or not selection else next(n for n in self.data.outline if n.id == selection[0])
        dialog = Form(self.root, "Review book map section")
        options = {"Book root": None, **{f"{item.title} [{item.id[-6:]}]": item.id for item in self.data.outline if item != node}}
        default = next((key for key, value in options.items() if node and value == node.parent_id), "Book root")
        dialog.entry("title", "Section title", node.title if node else "")
        dialog.entry("parent", "Parent section", default, choices=list(options))
        dialog.entry("start", "First explanation anchor (page.line)", point_text(node.start) if node else "")
        dialog.entry("end", "Exclusive end anchor (page.line)", point_text(node.end) if node else "")
        dialog.entry("sequence", "Tree display order", str(node.sequence if node else len(self.data.outline)))
        ttk.Label(dialog.body, text="Moving a shared edge updates the touching section.").pack(anchor="w", pady=(5, 0))
        def submit():
            save_outline(self.project, self.data.snapshot.revision, node_id=node.id if node else None,
                         title=dialog.get("title"), parent_id=options[dialog.get("parent")], start=read_point(dialog.get("start")),
                         end=read_point(dialog.get("end")), sequence=int(dialog.get("sequence")))
            self.reload()
            self.note.set("Book map revision saved.")
        dialog.action("Save section", submit)

    def render_bank(self):
        clear(self.bank_tree)
        occurrences = list(self.data.bank.occurrences) if self.data else []
        fragments = list(self.data.bank.fragments) if self.data else []
        all_rows = [(item.id, (item.original_number or "Unnumbered", " | ".join(item.labels), item.stem))
                    for item in occurrences] + [(f"fragment-{i}", ("Fragment", item.reason, item.text or item.file))
                                                for i, item in enumerate(fragments)]
        self.bank_page = min(self.bank_page, max(0, ceil(len(all_rows) / PAGE_SIZE) - 1))
        self._rows(self.bank_tree, all_rows, self.bank_page, self.bank_range)
        if self.data:
            self.bank_range.set(f"{self.bank_range.get()}  ·  {len(occurrences):,} occurrences  ·  {len(fragments):,} fragments")

    def _rows(self, tree, rows, page, label):
        offset = page * PAGE_SIZE
        end = min(len(rows), offset + PAGE_SIZE)
        label.set(f"{offset + 1:,} to {end:,} of {len(rows):,}" if rows else "0 items")
        for id, values in rows[offset:end]:
            tree.insert("", "end", iid=id, values=values)

    def select_bank(self, _=None):
        selected = self.bank_tree.selection()
        if not selected or not self.data:
            return
        id = selected[0]
        if id.startswith("fragment-"):
            fragment = self.data.bank.fragments[int(id.split("-")[1])]
            display_into(self.bank_detail, f"{fragment.reason}\n{fragment.file} · PDF page {fragment.page or 'n/a'} · line {fragment.line or 'n/a'}\n\n{fragment.text}")
            return
        item = next(item for item in self.data.bank.occurrences if item.id == id)
        use = "\n\n".join(filter(None, (item.case_text, item.raw_stem, "\n".join(f"{o.label}. {o.raw}" for o in item.options))))
        related = next(q for q in self.questions.values() if any(o.id == item.id for o in q.occurrences))
        data = f"{item.file}\nOriginal {item.original_number or 'unnumbered'}  ·  {item.kind}  ·  {len(related.occurrences)} occurrence(s)\n"
        position = f"Physical pages {item.first_page or 'n/a'} to {item.last_page or 'n/a'}  ·  Lines {item.first_line or 'n/a'} to {item.last_line or 'n/a'}"
        notices = "\n".join((*item.repairs, *item.issues, *related.issues))
        display_into(self.bank_detail, f"{data}{position}\n{' | '.join(item.labels)}\n\n{use}\n\n{notices}")

    def edit_question_dialog(self):
        selected = self.bank_tree.selection()
        if not selected or not self.data or selected[0].startswith("fragment-"):
            return
        item = next(o for o in self.data.bank.occurrences if o.id == selected[0])
        dialog = Form(self.root, "Correct bank occurrence")
        dialog.entry("stem", "Question stem", item.raw_stem, height=3)
        dialog.entry("case", "Case text", item.case_text, height=2)
        dialog.entry("labels", "Exam labels separated by |", " | ".join(item.labels))
        dialog.entry("kind", "Question type", item.kind if item.kind != "unknown" else "single_best",
                     choices=["single_best", "true_false"])
        dialog.entry("options", "Options in order, with labels", "\n".join(f"{o.label}. {o.text}" for o in item.options), height=5)
        dialog.entry("reviewer", "Reviewer")
        dialog.entry("reason", "Reason")
        def save():
            labels = labels_in(dialog.get("labels")) if dialog.get("labels").strip() else ()
            if dialog.get("labels").strip() and not labels:
                raise ValueError("Enter recognized exam labels.")
            options = []
            for index, option in enumerate(dialog.get("options").splitlines()):
                if not option.strip():
                    continue
                match = re.match(r"^([A-Ha-h0-9]+)[.)]\s*(.+)", option.strip())
                options.append((match[1].upper(), match[2]) if match else (chr(index + 65), option))
            if dialog.get("kind") == "true_false":
                if {option.strip().casefold() for _, option in options} != {"true", "false"}:
                    options = [("A", "True"), ("B", "False")]
            elif len(options) == 2 and {option.strip().casefold() for _, option in options} == {"true", "false"}:
                raise ValueError("Choose true_false for explicit True and False options.")
            correct_question(self.project, self.data.snapshot.revision, item.id, stem=dialog.get("stem"), case=dialog.get("case"),
                             labels=labels, options=options, reviewer=dialog.get("reviewer"), reason=dialog.get("reason"))
            self.reload()
            self.note.set("Question correction and provenance saved.")
        dialog.action("Save correction", save)

    def reset_review_filter(self):
        self.review_page = 0
        self.render_review()

    def shown_outcome(self, id):
        return display_outcome(self.outcomes[id], self.evidence, self.data.outline)

    def render_review(self):
        former = self.review_tree.selection()
        rows = []
        totals = Counter()
        clear(self.review_tree)
        values = {name: box.get() for name, box in self.filters.items()}
        for id, question in self.questions.items():
            outcome, anchor, path = self.shown_outcome(id)
            totals[outcome.status] += 1
            labels = set(question.labels)
            checks = {"Status": {outcome.status.label}, "Chapter": {node.title for node in path}, "Issue": set(outcome.reasons),
                      "Quality": {outcome.confidence}, "Exam": labels}
            if any(value != "All" and value not in checks[key] for key, value in values.items()):
                continue
            rows.append((id, (outcome.status.label, anchor.page if anchor else "", question.representative.stem)))
        self.review_page = min(self.review_page, max(0, ceil(len(rows) / PAGE_SIZE) - 1))
        self._rows(self.review_tree, rows, self.review_page, self.review_range)
        if former and self.review_tree.exists(former[0]):
            self.review_tree.selection_set(former[0])
        total = len(self.questions)
        done = total - totals[Status.PENDING]
        verified = sum(totals[status] for status in VERIFIED)
        self.progress.set(100 * done / total if total else 0)
        elapsed = max(0, int(monotonic() - self.runner.started)) if self.runner and self.runner.started else None
        runtime = f"  ·  {elapsed // 60}:{elapsed % 60:02d} elapsed" if elapsed is not None else ""
        self.counts.set(f"{done:,}/{total:,} processed  ·  {verified:,} supported  ·  {totals[Status.REVIEW]:,} for review" + runtime)

    def select_review(self, _=None):
        selected = self.review_tree.selection()
        if not selected:
            return
        id = selected[0]
        if id not in self.questions:
            return
        question = self.questions[id]
        outcome, anchor, path = self.shown_outcome(id)
        stem = question.representative
        option_info = {item.index: item for item in outcome.judgments}
        references = []
        if outcome.proof:
            references.extend((*outcome.proof.necessary, *outcome.proof.additional))
        references.extend(outcome.partial)
        self.ref_ids = [span_id for span_id in dict.fromkeys(references) if span_id in self.evidence.spans]
        labels = [f"PDF {span.position.page} · line {span.position.line_rank} · {span.text[:62]}"
                  for span in (self.evidence.spans[span_id] for span_id in self.ref_ids)]
        self.ref_picker.configure(values=labels)
        if labels:
            self.ref_picker.current(0)
        else:
            self.ref_picker.set("")
        options = "\n".join(f"{option.label}. {option.text}  [{option_info[index].truth}]" if index in option_info else
                            f"{option.label}. {option.text}" for index, option in enumerate(question.options))
        answer = ""
        if outcome.selected is not None and outcome.selected < len(question.options):
            choice = question.options[outcome.selected]
            answer = f"Selected answer {choice.label}. {choice.text}"
        crumb = " › ".join(node.title for node in path)
        if crumb and outcome.chapter_override:
            crumb += " [reviewer placement]"
        text = [f"{outcome.status.label} · {outcome.confidence}", crumb, " | ".join(question.labels), stem.case_text, stem.stem,
                options, answer, polarity_description(question), outcome.proof.explanation if outcome.proof else "", *outcome.reasons, *outcome.coverage.search_limits]
        display_into(self.review_detail, "\n\n".join(filter(None, text)))
        if anchor:
            line = next((span for span in self.evidence.spans.values() if span.position == anchor), None)
            self.review_viewer.go(anchor.page, line)
        elif self.ref_ids:
            self.jump_reference()

    def jump_reference(self, _=None):
        idx = self.ref_picker.current()
        if 0 <= idx < len(self.ref_ids):
            span = self.evidence.spans[self.ref_ids[idx]]
            self.review_viewer.go(span.position.page, span)

    def review_dialog(self):
        selection = self.review_tree.selection()
        if not selection or not self.data:
            return
        id = selection[0]
        question = self.questions[id]
        outcome = self.outcomes[id]
        dialog = Form(self.root, "Record reviewer decision")
        modes = {"Manual answer": "manual", "Verify answer with textbook lines": "verified",
                 "Change chapter classification": "classification", "Recheck with local models": "requeue"}
        dialog.entry("mode", "Action", next(iter(modes)), choices=list(modes))
        option_map = {f"{opt.label}. {opt.text}": i for i, opt in enumerate(question.options)}
        chosen = next((name for name, i in option_map.items() if outcome.selected == i), "")
        dialog.entry("answer", "Answer choice", chosen, choices=["", *option_map])
        refs = outcome.proof.necessary if outcome.proof else outcome.partial
        initial = ", ".join(point_text(self.evidence.spans[s].position) for s in refs if s in self.evidence.spans)
        dialog.entry("refs", "Textbook anchors (page.line, separated by commas)", initial)
        chapters = {"Automatic": None, **{f"{node.title} [{node.id[-6:]}]": node.id for node in self.data.outline}}
        current = next((title for title, node_id in chapters.items() if node_id == outcome.chapter_override), "Automatic")
        dialog.entry("chapter", "Chapter placement", current, choices=list(chapters))
        dialog.entry("reviewer", "Reviewer")
        dialog.entry("reason", "Reason or evidence explanation", height=3)
        acknowledge = tk.BooleanVar(value=False)
        ttk.Checkbutton(dialog.body, text="I verified that the cited textbook lines establish this answer",
                        variable=acknowledge).pack(anchor="w", pady=(5, 0))
        def submit():
            mode = modes[dialog.get("mode")]
            if mode == "verified" and not acknowledge.get():
                raise ValueError("Confirm the cited lines before saving textbook verification.")
            points = [read_point(text) for text in dialog.get("refs").split(",") if text.strip()]
            by_point = {span.position: span.id for span in self.evidence.spans.values()}
            if any(point not in by_point for point in points):
                raise ValueError("At least one physical anchor could not be found.")
            amend_decision(self.project, self.data.snapshot.revision, id, reviewer=dialog.get("reviewer"),
                           reason=dialog.get("reason"), mode=mode, selected=option_map.get(dialog.get("answer")),
                           span_ids=[by_point[point] for point in points], chapter=chapters[dialog.get("chapter")])
            self.reload()
            self.note.set("Reviewer decision saved with its audit history.")
        dialog.action("Save decision", submit)

    def start(self):
        if not self.data or self.busy or self.runner:
            return
        if not self.questions:
            self.note.set("No parsed questions are ready. Review the bank fragments.")
            return
        if not self.data.settings:
            self.note.set("Choose a verified offline model pack, or run the synthetic sample.")
            return
        def launch():
            self.runner = Runner(self.project).start()
            self.note.set("Starting analysis")
            self.tabs.select(self.review_tab)
        self.safe(launch)

    def pause(self):
        if self.runner:
            self.runner.request_pause()
            self.note.set("Pausing analysis. Committed results are available.")

    def tick(self):
        try:
            while True:
                kind, value = self.tasks.get_nowait()
                if kind == "progress":
                    self.note.set(value)
                elif kind == "success":
                    self.busy = False
                    callback, result = value
                    self.safe(lambda: callback(result))
                else:
                    self.busy = False
                    error, callback = value
                    callback(error) if callback else self.note.set(str(error))
        except Empty:
            pass
        if self.runner:
            events = self.runner.poll()
            changed = False
            for kind, value in events:
                if kind == "item":
                    changed = True
                elif kind in {"error", "stage"}:
                    self.note.set(value)
                elif kind == "done":
                    self.note.set(f"Analysis finished in {value['seconds']:.1f} seconds.")
            if changed:
                current = self.project.snapshot(artifact_names=())
                if self.data and current.revision == self.data.snapshot.revision:
                    self.outcomes = {id: Outcome.load(current.outcomes.get(id)) for id in self.questions}
                    self.render_review()
            if not self.runner.running:
                exit_code = self.runner.process.exitcode
                self.runner.close()
                self.runner = None
                self.safe(self.reload)
                if exit_code:
                    self.note.set("Analysis was interrupted. Saved items remain available. Select Start or resume.")
        if self.closing and not self.runner and not self.busy:
            self.root.destroy()
            return
        self.root.after(190, self.tick)

    def close(self):
        if self.runner or self.busy:
            self.closing = True
            self.pause()
            self.note.set("Waiting for the current operation to save.")
        else:
            self.root.destroy()

    def publish_export(self, destination, formats):
        from .export import export_project
        project = self.project
        self.run_task("Building and checking report files", lambda: export_project(project, destination, formats=formats),
                      lambda path: self.note.set(f"Exported report to {path}"))

    def export_dialog(self):
        if not self.data or self.busy:
            return
        dialog = Form(self.root, "Export a report snapshot")
        ttk.Label(dialog.body, text="Report formats").pack(anchor="w")
        checks = {}
        for key, name in (("pdf", "PDF"), ("docx", "Word DOCX"), ("txt", "UTF-8 TXT"), ("json", "Platform and evidence JSON")):
            checks[key] = tk.BooleanVar(value=True)
            ttk.Checkbutton(dialog.body, text=name, variable=checks[key]).pack(anchor="w")
        def submit():
            formats = [key for key, value in checks.items() if value.get()]
            if not formats:
                raise ValueError("Select at least one format.")
            folder = filedialog.askdirectory(parent=dialog, title="Choose a parent folder for the report")
            if folder:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
                self.publish_export(Path(folder) / f"MCQ-report-{stamp}", formats)
        dialog.action("Export", submit)


def launch(project_dir=None):
    root = tk.Tk()
    App(root, project_dir)
    root.mainloop()
