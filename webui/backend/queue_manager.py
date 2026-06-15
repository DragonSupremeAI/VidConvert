"""Job queue for parallel video conversion."""

import asyncio
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass
class Job:
    id: str
    input_path: str
    output_dir: str
    codec: str
    quality: str
    use_gpu: bool
    status: JobStatus = JobStatus.PENDING
    progress: float = 0.0
    eta: Optional[float] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    input_size: int = 0
    output_size: int = 0
    output_path: Optional[str] = None
    src_codec: Optional[str] = None
    skipped_encode: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "input_path": self.input_path,
            "filename": os.path.basename(self.input_path),
            "output_dir": self.output_dir,
            "codec": self.codec,
            "quality": self.quality,
            "use_gpu": self.use_gpu,
            "status": self.status,
            "progress": round(self.progress, 1),
            "eta": round(self.eta, 0) if self.eta is not None else None,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "input_size": self.input_size,
            "output_size": self.output_size,
            "output_path": self.output_path,
            "src_codec": self.src_codec,
            "skipped_encode": self.skipped_encode,
        }


class QueueManager:
    def __init__(self, max_workers: int = 2):
        self.jobs: Dict[str, Job] = {}
        self._pending: Optional[asyncio.Queue] = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._max_workers = max_workers
        self._cancel_events: Dict[str, threading.Event] = {}
        self._on_update: Optional[Callable] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._active_tasks: Set[str] = set()

    def set_update_callback(self, cb: Callable):
        self._on_update = cb

    async def start(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop
        self._pending = asyncio.Queue()
        self._executor = ThreadPoolExecutor(max_workers=self._max_workers)
        asyncio.create_task(self._dispatcher())

    async def _dispatcher(self):
        semaphore = asyncio.Semaphore(self._max_workers)

        async def run_slot(job: Job):
            async with semaphore:
                await self._run_job(job)

        while True:
            job = await self._pending.get()
            if job.status == JobStatus.CANCELLED:
                self._pending.task_done()
                continue
            asyncio.create_task(run_slot(job))
            self._pending.task_done()

    async def _run_job(self, job: Job):
        from converter import convert

        job.status = JobStatus.RUNNING
        job.started_at = time.time()
        job.input_size = os.path.getsize(job.input_path) if os.path.exists(job.input_path) else 0
        self._active_tasks.add(job.id)
        cancel_ev = self._cancel_events.get(job.id, threading.Event())
        self._cancel_events[job.id] = cancel_ev
        await self._notify()

        # Build output path
        stem = Path(job.input_path).stem
        from converter import CODEC_EXTS
        ext = CODEC_EXTS.get(job.codec) or Path(job.input_path).suffix
        output_path = os.path.join(job.output_dir, f"{stem}_converted{ext}")
        os.makedirs(job.output_dir, exist_ok=True)

        def on_progress(pct: float, eta: Optional[float]):
            job.progress = pct
            job.eta = eta
            if self._loop and not self._loop.is_closed():
                asyncio.run_coroutine_threadsafe(self._notify(), self._loop)

        try:
            result = await asyncio.get_event_loop().run_in_executor(
                self._executor,
                lambda: convert(
                    input_path=job.input_path,
                    output_path=output_path,
                    codec=job.codec,
                    quality=job.quality,
                    use_gpu=job.use_gpu,
                    on_progress=on_progress,
                    cancel_event=cancel_ev,
                ),
            )
            job.output_path = result["output_path"]
            job.output_size = result["output_size"]
            job.src_codec = result["src_codec"]
            job.skipped_encode = result["skipped_encode"]
            job.progress = 100.0
            job.status = JobStatus.DONE
        except InterruptedError:
            job.status = JobStatus.CANCELLED
        except Exception as exc:
            job.status = JobStatus.ERROR
            job.error = str(exc)
        finally:
            job.finished_at = time.time()
            self._active_tasks.discard(job.id)
            await self._notify()

    async def _notify(self):
        if self._on_update:
            try:
                await self._on_update()
            except Exception:
                pass

    def add_job(
        self,
        input_path: str,
        output_dir: str,
        codec: str = "hevc",
        quality: str = "balanced",
        use_gpu: bool = True,
    ) -> Job:
        job = Job(
            id=str(uuid.uuid4()),
            input_path=input_path,
            output_dir=output_dir,
            codec=codec,
            quality=quality,
            use_gpu=use_gpu,
        )
        self.jobs[job.id] = job
        self._cancel_events[job.id] = threading.Event()
        if self._pending is not None:
            self._pending.put_nowait(job)
        return job

    def cancel_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job:
            return False
        ev = self._cancel_events.get(job_id)
        if ev:
            ev.set()
        if job.status == JobStatus.PENDING:
            job.status = JobStatus.CANCELLED
        return True

    def remove_job(self, job_id: str) -> bool:
        self.cancel_job(job_id)
        return self.jobs.pop(job_id, None) is not None

    def list_jobs(self) -> List[dict]:
        return [j.to_dict() for j in self.jobs.values()]

    def set_workers(self, n: int):
        self._max_workers = max(1, n)
        old = self._executor
        self._executor = ThreadPoolExecutor(max_workers=self._max_workers)
        if old:
            old.shutdown(wait=False)

    @property
    def active_count(self) -> int:
        return len(self._active_tasks)
