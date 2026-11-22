"""Public upload-manager interface for the shared Redis FIFO upload queue.

Every ingestion source must use this interface so whole-file transfers share the
same bounded concurrency across processes. Provider-level chunk concurrency
remains configured independently by each DataCenter implementation.
"""

from core.utils.ingestion_queue import (
    UPLOAD_CONCURRENCY,
    IngestionUploadTicket,
    cancel_ingestion_upload,
    enqueue_ingestion_upload,
    ingestion_upload_slot,
)

__all__ = [
    "UPLOAD_CONCURRENCY",
    "IngestionUploadTicket",
    "cancel_ingestion_upload",
    "enqueue_ingestion_upload",
    "ingestion_upload_slot",
]
