"""Desktop editor for each multiplayer league's complete owned-car priority list."""

from __future__ import annotations

import json
import argparse
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from ma9_agent.selection_editor import SelectionEditor
from ma9_agent.selection_strategy import LEAGUES


PORTABLE_ROOT_MARKER = ".ma9-portable-root"


def has_catalog(path: Path) -> bool:
    """Report whether a root carries the catalog the selection editor reads."""
    return (path / "data/generated/vehicle_catalog.json").is_file() and \
        (path / "data/generated/champion_rotation.json").is_file()


def _portable_root(starts: tuple[Path, ...]) -> Path | None:
    """Return the first marked isolation boundary, nearest ancestor first.

    A marker is a plain empty file at a portable package root. The first marker
    wins and is never crossed, so one account's GUI cannot read another
    account's catalog.
    """
    seen: list[Path] = []
    for start in starts:
        for candidate in (start, *start.parents):
            if candidate in seen:
                continue
            seen.append(candidate)
            if (candidate / PORTABLE_ROOT_MARKER).is_file():
                return candidate
    return None


def find_project_root(executable: Path, working_directory: Path,
                      configured: str | None = None) -> Path:
    """Find data beside a release exe or above a development build exe.

    Priority: an explicit configured root, then an explicit portable package
    marker, then the original account-root-first search with a data-root
    fallback.
    """
    if configured:
        root = Path(configured).resolve()
        if has_catalog(root):
            return root
        raise FileNotFoundError(f"MA9_PROJECT_ROOT 中缺少车辆目录：{root}")
    # A portable package opts into isolation. Search the executable's ancestry
    # before cwd so launching it from another account cannot redirect it.
    if (marked := _portable_root((executable.resolve().parent,
                                  working_directory.resolve()))) is not None:
        if has_catalog(marked):
            return marked
        raise FileNotFoundError(f"便携包根缺少车辆目录：{marked}")

    candidates: list[Path] = []
    for start in (executable.resolve().parent, working_directory.resolve()):
        candidates.extend((start, *start.parents))
    candidates = list(dict.fromkeys(candidates))
    return next((path for path in candidates if has_catalog(path) and
                 (path / "config/garage.json").is_file()),
                next((path for path in candidates if has_catalog(path)),
                     None)) or _missing_project_root(executable)


def _missing_project_root(executable: Path) -> Path:
    raise FileNotFoundError(f"在 {executable.parent} 及其上级目录未找到 MA9 的车辆数据")


def project_root() -> Path:
    executable = Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)
    return find_project_root(executable, Path.cwd(), os.environ.get("MA9_PROJECT_ROOT"))


class SelectionWindow(tk.Tk):
    def __init__(self, root: Path, *, personal_garage_path: Path | None = None,
                 draft_path: Path | None = None):
        super().__init__()
        self.title("MA9 多人选车顺序")
        self.geometry("800x660")
        self.minsize(650, 480)
        self.editor = SelectionEditor(root, personal_garage_path=personal_garage_path,
                                      draft_path=draft_path)
        if self.editor.personal_source is not None:
            self.title(f"MA9 选车顺序草稿 · {self.editor.personal_source['account_label']}")
        self.rank = tk.StringVar(value=self._current_rank(root))
        self.query = tk.StringVar()
        self.status = tk.StringVar(value="每个段位包含该段位及以下所有已确认拥有的车辆；排在前面的车优先使用。")
        self.visible_ids: list[str] = []
        self.dirty = False

        if self.editor.personal_source is not None:
            self._build_personal_ui()
            self.protocol("WM_DELETE_WINDOW", self.close)
            self.refresh()
            return

        heading = ttk.Frame(self, padding=12)
        heading.pack(fill="x")
        ttk.Label(heading, text="当前段位").pack(side="left")
        rank_select = ttk.Combobox(heading, textvariable=self.rank, values=LEAGUES,
                                   state="readonly", width=12)
        rank_select.pack(side="left", padx=(8, 25))
        rank_select.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        ttk.Label(heading, text="查找车辆").pack(side="left")
        ttk.Entry(heading, textvariable=self.query).pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.query.trace_add("write", lambda *_: self.refresh())

        body = ttk.Frame(self, padding=(12, 0, 12, 8))
        body.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(body, font=("Microsoft YaHei UI", 11),
                                  activestyle="none", exportselection=False)
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.listbox.yview)
        scrollbar.pack(side="left", fill="y")
        self.listbox.configure(yscrollcommand=scrollbar.set)
        self.listbox.bind("<Control-Up>", lambda _event: self.move("up"))
        self.listbox.bind("<Control-Down>", lambda _event: self.move("down"))

        buttons = ttk.Frame(body, padding=(12, 0, 0, 0))
        buttons.pack(side="right", fill="y")
        for label, direction in (("置顶", "top"), ("上移", "up"), ("下移", "down"), ("置底", "bottom")):
            ttk.Button(buttons, text=label, command=lambda d=direction: self.move(d)).pack(fill="x", pady=3)
        ttk.Separator(buttons).pack(fill="x", pady=14)
        ttk.Button(buttons, text="恢复本段位默认顺序", command=self.reset).pack(fill="x", pady=3)
        ttk.Button(buttons, text="保存", command=self.save).pack(fill="x", pady=14)
        ttk.Separator(buttons).pack(fill="x", pady=5)
        test_state = "disabled" if self.editor.personal_source is not None else "normal"
        ttk.Button(buttons, text="从起点定位测试", state=test_state, command=lambda: self.location_test("start")).pack(fill="x", pady=3)
        ttk.Button(buttons, text="从终点定位测试", state=test_state, command=lambda: self.location_test("end")).pack(fill="x", pady=3)

        ttk.Label(self, textvariable=self.status, wraplength=760, padding=(12, 0, 12, 12)).pack(fill="x")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def _build_personal_ui(self) -> None:
        """MAA-style navigation, content cards and explicit local draft status."""
        self.geometry("1080x760")
        self.minsize(980, 680)
        self.configure(background="#f3f5f9")
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Draft.TFrame", background="#f3f5f9")
        style.configure("Card.TFrame", background="white")
        style.configure("Card.TLabel", background="white", foreground="#253247", font=("Microsoft YaHei UI", 10))
        style.configure("Title.TLabel", background="white", foreground="#18263b", font=("Microsoft YaHei UI", 17, "bold"))
        style.configure("Accent.TButton", background="#3769ce", foreground="white", padding=(14, 10))
        style.map("Accent.TButton", background=[("active", "#2858b8")])
        style.configure("TButton", padding=(10, 7), font=("Microsoft YaHei UI", 10))
        shell = ttk.Frame(self, style="Draft.TFrame", padding=18)
        shell.pack(fill="both", expand=True)
        sidebar = ttk.Frame(shell, style="Card.TFrame", padding=18, width=180)
        sidebar.pack(side="left", fill="y", padx=(0, 16))
        ttk.Label(sidebar, text="MA9", style="Title.TLabel").pack(anchor="w")
        ttk.Label(sidebar, text="个人选车顺序", style="Card.TLabel").pack(anchor="w", pady=(3, 20))
        for league in LEAGUES:
            count = len(self.editor.strategy["priorities"][league])
            ttk.Button(sidebar, text=f"{league}     {count}",
                       command=lambda value=league: self._choose_rank(value)).pack(fill="x", pady=3)
        ttk.Label(sidebar, text="离线草稿\n未激活配置", style="Card.TLabel").pack(side="bottom", anchor="w", pady=12)
        content = ttk.Frame(shell, style="Draft.TFrame")
        content.pack(side="left", fill="both", expand=True)
        header = ttk.Frame(content, style="Card.TFrame", padding=18)
        header.pack(fill="x", pady=(0, 14))
        ttk.Label(header, text=self.editor.personal_source["account_label"], style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text=f"{len(self.editor.garage['vehicles'])} 辆已拥有 · 原个人文件只读 · 排序仅保存到本地草稿",
                  style="Card.TLabel").pack(anchor="w", pady=(7, 0))
        card = ttk.Frame(content, style="Card.TFrame", padding=18)
        card.pack(fill="both", expand=True)
        self.section = ttk.Label(card, text="车辆优先顺序", style="Card.TLabel")
        self.section.pack(anchor="w")
        ttk.Label(card, text="按当前段位及以下联赛展示；实时燃油、星级与参赛资格需另行确认。",
                  style="Card.TLabel").pack(anchor="w", pady=(5, 12))
        search = ttk.Frame(card, style="Card.TFrame")
        search.pack(fill="x", pady=(0, 12))
        ttk.Label(search, text="查找车辆", style="Card.TLabel").pack(side="left", padx=(0, 12))
        entry = ttk.Entry(search, textvariable=self.query)
        entry.pack(side="left", fill="x", expand=True)
        self.query.trace_add("write", lambda *_: self.refresh())
        table = ttk.Frame(card, style="Card.TFrame")
        table.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(table, font=("Microsoft YaHei UI", 11), background="white",
                                 foreground="#253247", selectbackground="#e2ebff", selectforeground="#163b78",
                                 borderwidth=0, highlightthickness=1, highlightbackground="#e2e6ef",
                                 activestyle="none", exportselection=False)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(table, command=self.listbox.yview)
        scroll.pack(side="left", fill="y")
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.bind("<Control-Up>", lambda _: self.move("up"))
        self.listbox.bind("<Control-Down>", lambda _: self.move("down"))
        actions = ttk.Frame(card, style="Card.TFrame")
        actions.pack(fill="x", pady=(14, 0))
        for label, direction in [("置顶", "top"), ("上移", "up"), ("下移", "down"), ("置底", "bottom")]:
            ttk.Button(actions, text=label, command=lambda d=direction: self.move(d)).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="恢复默认", command=self.reset).pack(side="left")
        ttk.Button(actions, text="保存草稿", style="Accent.TButton", command=self.save).pack(side="right")
        footer = ttk.Frame(content, style="Card.TFrame", padding=14)
        footer.pack(fill="x", pady=(14, 0))
        ttk.Label(footer, textvariable=self.status, style="Card.TLabel", wraplength=760).pack(anchor="w")

    def _choose_rank(self, league: str) -> None:
        self.rank.set(league)
        self.refresh()

    @staticmethod
    def _current_rank(root: Path) -> str:
        try:
            rank = json.loads((root / "data/multiplayer_profile.json").read_text(encoding="utf-8"))["current_league"]
            return rank if rank in LEAGUES else "青铜"
        except (OSError, KeyError, ValueError):
            return "青铜"

    def refresh(self, selected_id: str | None = None) -> None:
        rank = self.rank.get()
        if hasattr(self, "section"):
            self.section.configure(text=f"{rank} · 车辆优先顺序")
        query = self.query.get().casefold().strip()
        self.visible_ids = [vehicle_id for vehicle_id in self.editor.strategy["priorities"][rank]
                            if query in self.editor.vehicles[vehicle_id]["title"].casefold()]
        self.listbox.delete(0, "end")
        for vehicle_id in self.visible_ids:
            vehicle = self.editor.vehicles[vehicle_id]
            actual = self.editor.strategy["priorities"][rank].index(vehicle_id) + 1
            self.listbox.insert("end", f"{actual:3}.  [{vehicle['league']}]  {vehicle['title']}")
        if selected_id in self.visible_ids:
            position = self.visible_ids.index(selected_id)
            self.listbox.selection_set(position)
            self.listbox.see(position)
        suffix = "（查找时请先清空搜索框再排序）" if query else ""
        scope = "草稿，不代表实时参赛资格；" if self.editor.personal_source is not None else ""
        self.status.set(f"{scope}{rank}：{len(self.editor.strategy['priorities'][rank])} 辆可用；当前显示 {len(self.visible_ids)} 辆{suffix}")

    def move(self, direction: str) -> None:
        if self.query.get().strip():
            self.status.set("请先清空搜索框，再调整完整列表顺序。")
            return
        selected = self.listbox.curselection()
        if not selected:
            self.status.set("请先选中一辆车。")
            return
        vehicle_id = self.visible_ids[selected[0]]
        self.editor.move(self.rank.get(), vehicle_id, direction)
        self.dirty = True
        self.refresh(vehicle_id)

    def reset(self) -> None:
        if not messagebox.askyesno("恢复顺序", f"恢复 {self.rank.get()} 的默认顺序？", parent=self):
            return
        self.editor.reset(self.rank.get())
        self.dirty = True
        self.refresh()

    def save(self) -> None:
        try:
            self.editor.save()
        except (OSError, ValueError) as error:
            messagebox.showerror("保存失败", str(error), parent=self)
            return
        self.dirty = False
        self.status.set(f"已保存隔离草稿：{self.editor.path}；未激活选车配置。"
                        if self.editor.personal_source is not None else "已保存。下一局多人选车会读取新顺序。")

    def location_test(self, direction: str) -> None:
        selected = self.listbox.curselection()
        if not selected:
            self.status.set("请先选中要测试的车辆。")
            return
        vehicle_id = self.visible_ids[selected[0]]
        try:
            self.editor.write_location_test(vehicle_id, direction, repeats=3)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法设置定位测试", str(error), parent=self)
            return
        name = self.editor.vehicles[vehicle_id]["title"]
        edge = "起点" if direction == "start" else "终点"
        league = self.editor.vehicles[vehicle_id]["league"]
        note = "传奇列表无终点锚点，将从起点左滑搜索。" if league == "传奇" and direction == "end" else ""
        self.status.set(f"已设置：从 {league}{edge}寻找 {name}，重复 3 次。{note}请在 MA9 主程序运行“指定车辆定位测试”。")

    def close(self) -> None:
        if self.dirty and not messagebox.askyesno("未保存更改", "顺序尚未保存，仍要关闭吗？", parent=self):
            return
        self.destroy()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--personal-garage", type=Path)
    parser.add_argument("--draft", type=Path)
    args = parser.parse_args()
    if (args.personal_garage is None) != (args.draft is None):
        parser.error("--personal-garage and --draft must be supplied together")
    try:
        window = SelectionWindow(project_root(), personal_garage_path=args.personal_garage,
                                 draft_path=args.draft)
    except (OSError, KeyError, ValueError) as error:
        app = tk.Tk()
        app.withdraw()
        messagebox.showerror("无法打开选车顺序", str(error))
        app.destroy()
        raise SystemExit(1) from error
    window.mainloop()


if __name__ == "__main__":
    main()
