"""数据库 v2 的按作品连接路由。

``LibraryStore`` 持有共享库连接，并为请求内访问到的每部作品按需打开
``library/<gid>/work.sqlite3``。工作库连接会把共享库 ATTACH 成 ``shared``，
因此绝大多数原本针对单库写的 SQL（含 lines JOIN characters 等跨表查询）在
路由后的连接上无需改动即可工作。

未启用 v2（共享布局）时，:meth:`LibraryStore.for_game` 直接返回共享库连接，
保持 v1.0.7 的行为与测试兼容。
"""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Union

from .db import connect
from .work_database import (
    WORK_DB_NAME,
    WORK_LAYOUT,
    is_work_database,
    open_work_database_at,
    storage_layout,
    work_database_path,
)

ConnectionLike = Union[sqlite3.Connection, "LibraryStore"]


class WorkDatabaseUnavailable(RuntimeError):
    """v2 已启用，但某部作品缺少可用的工作库。"""


class LibraryStore:
    def __init__(
        self,
        shared: sqlite3.Connection,
        library_root: Optional[Path | str] = None,
        db_file: Optional[Path | str] = None,
        *,
        owns_shared: bool = False,
    ) -> None:
        self._shared = shared
        self.library_root = Path(library_root).expanduser().resolve() if library_root is not None else None
        self.db_file = Path(db_file).expanduser().resolve() if db_file is not None else None
        self._owns_shared = owns_shared
        self._work_conns: Dict[str, sqlite3.Connection] = {}
        self.layout = storage_layout(shared)
        self.work_enabled = self.layout == WORK_LAYOUT

    # -- 构造与生命周期 -----------------------------------------------------
    @classmethod
    def open(cls, db_file: Path | str, library_root: Path | str) -> "LibraryStore":
        return cls(connect(db_file), library_root, db_file, owns_shared=True)

    @classmethod
    def wrap(cls, conn: sqlite3.Connection, library_root: Optional[Path | str] = None) -> "LibraryStore":
        """兼容旧调用：把裸共享连接包成 store（不接管其关闭）。"""
        return cls(conn, library_root, None, owns_shared=False)

    @property
    def shared(self) -> sqlite3.Connection:
        return self._shared

    def refresh_layout(self) -> str:
        self.layout = storage_layout(self._shared)
        self.work_enabled = self.layout == WORK_LAYOUT
        return self.layout

    def close_game(self, game_id: str) -> None:
        conn = self._work_conns.pop(str(game_id), None)
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def commit(self) -> None:
        # 工作库连接上已 ATTACH 共享库，commit 会一并提交共享库上的写入。
        # 先提交共享连接：若共享连接与工作库连接都持有待写事务，先释放共享库的写锁，
        # 再由工作库连接提交其通过附加库写入的共享数据，避免同进程自锁。
        self._shared.commit()
        for conn in list(self._work_conns.values()):
            conn.commit()

    def rollback(self) -> None:
        for conn in list(self._work_conns.values()):
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        try:
            self._shared.rollback()
        except sqlite3.Error:
            pass

    def close(self) -> None:
        for gid in list(self._work_conns):
            self.close_game(gid)
        if self._owns_shared:
            self._shared.close()

    # -- 路由 ---------------------------------------------------------------
    def for_game(self, game_id: str) -> sqlite3.Connection:
        """返回该作品的读写连接。共享布局或未迁移作品返回共享库连接。"""
        gid = str(game_id)
        if not self.work_enabled:
            return self._shared
        cached = self._work_conns.get(gid)
        if cached is not None:
            return cached
        if self.library_root is None or self.db_file is None:
            raise WorkDatabaseUnavailable("当前连接没有可用的工作库根目录")
        if not gid or gid in (".", "..") or any(ch in gid for ch in "/\\\x00:"):
            raise WorkDatabaseUnavailable(f"不安全的作品 ID：{gid!r}")
        target = self.library_root / gid / WORK_DB_NAME
        try:
            conn = open_work_database_at(target, shared_db=self.db_file)
        except (FileNotFoundError, sqlite3.Error) as exc:
            raise WorkDatabaseUnavailable(f"作品工作库不存在或未完成迁移：{gid}") from exc
        self._work_conns[gid] = conn
        return conn

    def has_work_database(self, game_id: str) -> bool:
        if self.library_root is None:
            return False
        return is_work_database(work_database_path(self.library_root, game_id))

    # -- line_uid → 作品 ----------------------------------------------------
    def line_owner(self, line_uid: str) -> Optional[str]:
        """由共享目录表解析一句台词所属作品，避免扫描全部工作库。"""
        uid = str(line_uid)
        if not self.work_enabled:
            # v1 共享布局里 lines 仍是权威来源；目录表只做兜底。
            row = self._shared.execute("SELECT game_id FROM lines WHERE line_uid=?", (uid,)).fetchone()
            if row is not None:
                return str(row[0])
            row = self._shared.execute("SELECT game_id FROM line_directory WHERE line_uid=?", (uid,)).fetchone()
            return str(row[0]) if row is not None else None
        row = self._shared.execute("SELECT game_id FROM line_directory WHERE line_uid=?", (uid,)).fetchone()
        if row is not None:
            return str(row[0])
        # 目录缺失的极小概率兜底（例如从更旧的数据库升级且跳过了激活回填）。
        for (gid,) in self._shared.execute("SELECT id FROM games ORDER BY id").fetchall():
            try:
                conn = self.for_game(str(gid))
            except WorkDatabaseUnavailable:
                continue
            if conn.execute("SELECT 1 FROM lines WHERE line_uid=?", (uid,)).fetchone():
                return str(gid)
        return None

    def line_connection(self, line_uid: str) -> Optional[sqlite3.Connection]:
        owner = self.line_owner(line_uid)
        if not owner:
            return None
        return self.for_game(owner)

    # -- 列表辅助 -----------------------------------------------------------
    def game_ids(self) -> List[str]:
        return [str(r[0]) for r in self._shared.execute("SELECT id FROM games ORDER BY id").fetchall()]


def game_conn(source: ConnectionLike, game_id: str) -> sqlite3.Connection:
    """接受裸连接（旧测试/旧调用）或 LibraryStore，返回负责该作品的连接。"""
    if isinstance(source, LibraryStore):
        return source.for_game(str(game_id))
    return source


def shared_conn(source: ConnectionLike) -> sqlite3.Connection:
    if isinstance(source, LibraryStore):
        return source.shared
    return source


class SwitchGate:
    """数据库布局切换闸门：请求可并发进入，自动迁移/回退独占执行。

    桌面版默认延迟启动，自动激活发生在前台窗口可交互之后。开启自动迁移时：
    - 普通 API 请求调用 :meth:`enter` / :meth:`leave`（中间件持有到响应结束）；
    - 启动线程在切换与维护期间调用 :meth:`exclusive`；
    - 独占期间新请求等待，已进入的请求先完成，然后再从共享库一致地迁移。
    切换完成后读取共享库 meta 的新布局，不会出现“迁移中修改旧库、切换后丢失”。
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._blocked = False
        self._active = 0

    def enter(self) -> None:
        with self._cond:
            while self._blocked:
                self._cond.wait()
            self._active += 1

    def leave(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            if self._active == 0:
                self._cond.notify_all()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        with self._cond:
            while self._blocked:
                self._cond.wait()
            self._blocked = True
            while self._active > 0:
                self._cond.wait()
        try:
            yield
        finally:
            with self._cond:
                self._blocked = False
                self._cond.notify_all()
