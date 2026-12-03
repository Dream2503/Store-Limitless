import {useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {useLocation, useNavigate} from "react-router-dom";
import {API_URL, iconBtn, iconBtnDanger} from "../constants.js";
import {formatFileSize, getToken} from "../utils.js";
import {uploadPercent as confirmedUploadPercent, displayPercent} from "../uploadProgress.js";

/* -------------------------------------------------------------------------- */
/*  Pure helpers                                                              */
/* -------------------------------------------------------------------------- */

const num = (value) => {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? Math.max(0, numeric) : 0;
};
const MAX_REASONABLE_ETA_SECONDS = 365 * 24 * 60 * 60;
const nullableMetric = (value, maximum = Number.MAX_VALUE) => {
    if (value == null || value === "") return null;
    const numeric = Number(value);
    return Number.isFinite(numeric) && numeric >= 0 && numeric <= maximum ? numeric : null;
};
const normalizePath = (value) => String(value ?? "").trim().replaceAll("\\", "/").replace(/\/+$/, "");
const leafOf = (value) => normalizePath(value).split("/").filter(Boolean).at(-1) || "";

/** Return only the leaf filename, never the torrent's enclosing directory. */
function getFileName(file) {
    const path = normalizePath(file?.path);
    const name = normalizePath(file?.name);
    return leafOf(path.includes("/") ? path : name || path) || "Unnamed file";
}

const getTorrentKey = (torrent, index) => String(torrent?.queueIndex ?? index);
const getItemSize = (item) => num(item?.total) || num(item?.size);
const isItemDownloadComplete = (item) => item?.download_complete === true
    || item?.download_complete == null
        && ["downloaded", "waiting_upload", "uploading", "completed"].includes(String(item?.status || ""));
const isHttpUrl = (value) => /^https?:\/\//i.test(String(value ?? "").trim());

function isYouTubeUrl(value) {
    try {
        const host = new URL(String(value ?? "").trim()).hostname.toLowerCase().replace(/^www\./, "");
        return host === "youtu.be" || host === "youtube.com" || host.endsWith(".youtube.com");
    } catch {
        return false;
    }
}

const PLACEHOLDER_NAMES = new Set(["link", "upload", "torrent", "watch", "shorts", "embed", "live", "video", "view", "download", "file", "uc", "open", "update_name_from_backend"]);

/** True when the backend hasn't produced a real title yet (still a URL, video id or placeholder). */
function isUnresolvedName(value, sourceIsYouTube) {
    if (isHttpUrl(value)) return true;
    const name = leafOf(value);
    if (!name || PLACEHOLDER_NAMES.has(name.toLowerCase())) return true;
    return sourceIsYouTube && /^[a-z0-9_-]{11}$/i.test(name);
}

const LINK_STAGES = {
    "discovering folder contents": "Discovering folder contents",
    "creating directories": "Creating directories",
    "downloading files": "Downloading files",
    "waiting for upload": "Waiting for upload",
    "waiting for an available transfer slot": "Waiting for transfer slot",
    "waiting for transfer slots": "Waiting for transfer slots",
    "connecting to source": "Connecting to source",
    "google drive folder import complete": "Completed",
    "http directory import complete": "Completed",
    "starting download": "Preparing download",
    "downloading file": "Downloading file",
    "downloading and uploading file": "Downloading file",
    "downloading video": "Downloading video",
    "downloading audio": "Downloading audio",
    "merging audio and video": "Merging audio and video",
    "uploading file": "Uploading",
    "uploading": "Uploading",
    "finalizing upload": "Finalizing upload",
};
const STAGES_WITH_PERCENT = new Set(["Downloading video", "Downloading audio", "Uploading"]);
const TORRENT_STATUS_POLL_MS = 100;
const TRAY_DOCK_STORAGE_KEY = "storelimitless:upload-tray-dock";
const TRAY_EDGE_GAP_PX = 16;
const TRAY_DRAG_THRESHOLD_PX = 4;
const TRAY_DOCK_ANIMATION_MS = 240;

const clampTrayCoordinate = (value, minimum, maximum) => (
    Math.max(minimum, Math.min(maximum, value))
);

function readSavedTrayDock() {
    try {
        const saved = JSON.parse(window.localStorage.getItem(TRAY_DOCK_STORAGE_KEY) || "null");
        if (
            saved
            && ["top", "right", "bottom", "left"].includes(saved.edge)
            && Number.isFinite(Number(saved.offset))
        ) {
            return {edge: saved.edge, offset: Math.max(TRAY_EDGE_GAP_PX, Number(saved.offset))};
        }
    } catch {
        // A blocked/invalid localStorage value should not prevent the tray opening.
    }

    return null;
}

function formatLinkStage(message) {
    const stage = String(message ?? "").trim().toLowerCase();
    if (stage.startsWith("upload complete of id=")) return "Finalizing upload";
    return LINK_STAGES[stage] || "";
}

/** Does this batch item belong to the given torrent? Prefers the queue index, falls back to the link. */
function belongsToTorrent(item, torrent, index) {
    const queueIndex = Number(torrent.queueIndex ?? index);
    return item.torrent_index != null ? Number(item.torrent_index) === queueIndex : item.torrent_link === torrent.link;
}

function getItemProgress(item, status) {
    const stageOnly = status === "downloading" && !num(item.download_total) && num(item.download_stage_total) > 0;
    const size = status === "downloading" ? num(item.download_total) || num(item.download_stage_total) || getItemSize(item) : getItemSize(item);
    const done = status === "completed";
    const currentTransfer = status === "downloading"
        ? num(stageOnly ? item.download_stage_transfer : item.download_transfer ?? item.transfer)
        : status === "uploading"
            ? num(item.upload_transfer ?? item.transfer)
            : num(item.transfer);
    const hasPublishedProgress = item.progress !== undefined && item.progress !== null;
    const percent = done ? 100 : hasPublishedProgress && status !== "downloading"
        ? Math.max(0, Math.min(100, num(item.progress)))
        : size ? Math.min(100, currentTransfer * 100 / size) : 0;
    return {size, percent, transfer: done || status === "downloaded" || status === "waiting_upload" ? size : currentTransfer};
}

/* -------------------------------------------------------------------------- */
/*  Visual tokens                                                             */
/* -------------------------------------------------------------------------- */

const DOWNLOAD_FILL = "bg-gradient-to-r from-[#279b68] to-[#3ecf8e]";
const UPLOAD_FILL = "bg-gradient-to-r from-[#3387c7] to-[#56c7db]";
const TEXT = {
    success: "text-[#3ecf8e]", danger: "text-[#ff7278]", active: "text-[#e8f0eb]", muted: "text-[#8ca296]",
};

/** One source of truth for how each item status looks. */
const ITEM_STATUS = {
    completed: {icon: "check_circle", label: "Done", tone: "success"},
    error: {icon: "error", label: "Failed", tone: "danger"},
    cancelled: {icon: "cancel", label: "Cancelled", tone: "danger"},
    skipped: {icon: "cancel", label: "Skipped", tone: "danger"},
    downloading: {icon: "cloud_download", label: "Downloading", tone: "active", transferring: true},
    waiting_slot: {icon: "schedule", label: "Waiting for transfer slot", tone: "muted"},
    connecting: {icon: "sync", label: "Connecting to source", tone: "muted"},
    waiting_upload: {icon: "cloud_done", label: "Waiting to upload", tone: "success"},
    uploading: {icon: "cloud_upload", label: "Uploading", tone: "active", transferring: true},
    downloaded: {icon: "cloud_done", label: "Downloaded", tone: "success"},
    queued: {icon: "schedule", label: "Queued", tone: "muted"},
    available: {icon: "schedule", label: "Available", tone: "muted"},
};

const ROW_SELECTOR = '[data-torrent-file-row="true"]';

/* -------------------------------------------------------------------------- */
/*  Small building blocks                                                     */

/* -------------------------------------------------------------------------- */

function Icon({name, className = "", style}) {
    return <span className={`material-symbols-outlined shrink-0 ${className}`} style={style} aria-hidden="true">{name}</span>;
}

function ProgressBar({percent, muted = false, className = "", fillClassName = DOWNLOAD_FILL, indeterminate = false}) {
    return <div role="progressbar" aria-valuemin={0} aria-valuemax={100}
                aria-valuenow={indeterminate ? undefined : Math.floor(percent)}
                aria-label={indeterminate ? "Progress amount unknown" : undefined}
                className={`relative h-1 overflow-hidden rounded-full bg-[#29372e] ${className}`}>
        <div className={`h-full rounded-full transition-[width] duration-500 ease-linear motion-reduce:transition-none ${indeterminate ? "w-1/3 animate-pulse" : ""} ${fillClassName} ${muted ? "opacity-40" : ""}`}
             style={indeterminate ? undefined : {width: `${percent}%`}}/>
    </div>;
}

function formatRate(bytesPerSecond) {
    // Unknown/stale telemetry is shown as unknown, never as a fabricated 0 B/s rate.
    const rate = nullableMetric(bytesPerSecond);
    return rate === null || rate <= 0 ? "Calculating speed" : `${formatFileSize(rate)}/s`;
}

function formatEta(seconds) {
    const eta = nullableMetric(seconds, MAX_REASONABLE_ETA_SECONDS);
    if (eta === null) return "Calculating ETA";
    const value = Math.ceil(eta);
    if (value < 60) return `${value}s left`;
    if (value < 3600) return `${Math.floor(value / 60)}m ${value % 60}s left`;
    const hours = Math.floor(value / 3600);
    const minutes = Math.floor((value % 3600) / 60);
    return `${hours}h ${minutes}m left`;
}

function TransferDetails({transfer, total, status, compact = false, inline = false, speed = 0, eta = null}) {
    if (num(total) <= 0) return null;

    const transferLabel = status === "downloading" ? "Downloaded" : status === "uploading" ? "Uploaded" : "Transferred";
    const done = status === "completed" || num(transfer) >= num(total);
    const finalizing = status === "uploading" && num(transfer) >= num(total);
    const layoutClass = inline
        ? "min-w-0 flex-nowrap gap-x-1.5 whitespace-nowrap text-[11px] leading-snug"
        : compact
            ? "ml-[23px] mt-1 flex-wrap gap-x-2 gap-y-1 text-[11px]"
            : "mt-1 flex-wrap gap-x-2 gap-y-1 text-[12px]";

    return <div className={`flex min-w-0 items-center font-mono tabular-nums text-[#789083] ${layoutClass}`}>
        <span>{transferLabel} {formatFileSize(Math.min(num(transfer), num(total)))} / {formatFileSize(total)}</span>
        {finalizing && <span className="text-[#9ab5a5]">· Finalizing</span>}
        {!done && status === "uploading" && formatFileSize(num(transfer)) === formatFileSize(num(total)) &&
            <span className="text-[#9ab5a5]">· {formatFileSize(num(total) - num(transfer))} remaining</span>}
        {!done && <>
            <span className="text-[#3b5144]">·</span>
            <span className="text-[#9ab5a5]">{formatRate(speed)}</span>
            <span className="text-[#3b5144]">·</span>
            <span>{eta !== null ? formatEta(eta) : "Calculating ETA"}</span>
        </>}
    </div>;
}

/** A single file/item line, shared by torrent panels and plain multi-item batches. */
function ItemRow({
    item,
    status,
    onCancel,
    canCancel = false,
    canceling = false,
    isYouTubePlaylist = false,
    defaultDownloadSpeed = 0,
    defaultUploadSpeed = 0,
    defaultDownloadEta = null,
    defaultUploadEta = null,
}) {
    const meta = ITEM_STATUS[status] || ITEM_STATUS.queued;
    const {size, percent, transfer} = getItemProgress(item, status);
    const name = getFileName(item);
    const downloading = status === "downloading";
    const uploading = status === "uploading";
    const downloadTotal = num(item.download_total) || size;
    const uploadTotal = num(item.upload_total) || size;
    const downloadComplete = isItemDownloadComplete(item);
    const hasDownloadMetrics = item.download_total != null
        || item.download_transfer != null
        || item.download_complete != null;
    // Keep both phases visible for every download-backed file while storage upload
    // is unfinished, including after the source download itself reaches 100%.
    const showTwoPhaseProgress = uploading && hasDownloadMetrics;
    const showWaitingDownloadProgress = ["waiting_upload", "downloaded"].includes(status) && hasDownloadMetrics;
    const concurrentTransfer = showTwoPhaseProgress && !downloadComplete;
    const downloadTransfer = downloadComplete
        ? downloadTotal || size || num(item.download_transfer)
        : Math.min(downloadTotal || size || Number.MAX_SAFE_INTEGER, num(item.download_transfer ?? (downloading ? item.transfer : 0)));
    const uploadTransfer = status === "completed"
        ? uploadTotal || size || num(item.upload_transfer)
        : Math.min(uploadTotal || size || Number.MAX_SAFE_INTEGER, num(item.upload_transfer ?? (uploading ? item.transfer : 0)));
    const downloadPercent = downloadTotal > 0 ? Math.min(100, downloadTransfer * 100 / downloadTotal) : 0;
    const uploadPercent = confirmedUploadPercent(uploadTransfer, uploadTotal, status === "completed");
    const downloadSpeed = item.download_speed == null ? num(defaultDownloadSpeed) : num(item.download_speed);
    const uploadSpeed = item.upload_speed == null ? num(defaultUploadSpeed) : num(item.upload_speed);
    const downloadEta = nullableMetric(item.download_eta == null ? defaultDownloadEta : item.download_eta, MAX_REASONABLE_ETA_SECONDS);
    const uploadEta = nullableMetric(item.upload_eta == null ? defaultUploadEta : item.upload_eta, MAX_REASONABLE_ETA_SECONDS);
    const sourceStage = String(item.message || "").toLowerCase();
    const preparingDownload = isYouTubePlaylist && !downloadComplete
        && (status === "connecting" || (downloading && !sourceStage.includes("merging")
            && num(item.download_transfer ?? item.transfer) === 0
            && num(item.download_stage_transfer) === 0));
    const showPercent = Boolean(meta.transferring) && !preparingDownload;
    const statusLabel = preparingDownload ? "Preparing to download" :
        downloading && sourceStage.includes("merging") ? "Merging" :
        sourceStage === "downloading audio" ? "Downloading audio" :
        sourceStage === "downloading video" ? "Downloading video" :
        uploading && uploadTotal > 0 && uploadTransfer >= uploadTotal ? "Finalizing" : concurrentTransfer ? "Downloading + uploading" : meta.label;

    return <div className="min-w-0 rounded-md px-2 py-2 transition-colors hover:bg-white/[0.03]">
        <div className="flex min-w-0 items-center gap-2">
            <Icon name={concurrentTransfer ? "sync" : meta.icon}
                  className={`text-[17px] ${meta.tone === "muted" ? "text-[#5f7567]" : meta.tone === "danger" ? TEXT.danger : TEXT.success}`}/>
            <span className="min-w-0 flex-1 truncate text-[13px] text-[#d5e0d9]" title={name}>{name}</span>
            <span className={`shrink-0 text-[12px] tabular-nums ${TEXT[meta.tone]}`}>{statusLabel}</span>
            {canCancel && <button type="button" onClick={onCancel} disabled={canceling}
                className="ml-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[#ff9298] transition-colors hover:bg-[#512329]/70 disabled:cursor-wait disabled:opacity-50"
                title="Cancel this queued item" aria-label={`Cancel ${name}`}>
                <Icon name={canceling ? "hourglass_top" : "close"} className="text-[16px]"/>
            </button>}
        </div>
        {["error", "failed", "skipped"].includes(status) && item.message && <p
            className="ml-[23px] mt-1 break-words text-[11px] text-[#ff9298]"
            title={String(item.message)}>{String(item.message)}</p>}
        {showTwoPhaseProgress ? <div className="ml-[23px] mt-1.5 min-w-0 space-y-2">
            <div className="min-w-0 space-y-1">
                <div className="flex items-center justify-between gap-2 text-[10px] font-medium text-[#9ab5a5]">
                    <span>Download</span><span className="font-mono tabular-nums">{downloadTotal > 0 ? displayPercent(downloadPercent, 1) + "%" : "…"}</span>
                </div>
                <ProgressBar percent={downloadPercent} indeterminate={downloadTotal <= 0} fillClassName={DOWNLOAD_FILL}/>
                {downloadTotal > 0
                    ? <TransferDetails transfer={downloadTransfer} total={downloadTotal} status="downloading" inline speed={downloadSpeed} eta={downloadEta}/>
                    : <p className="font-mono text-[11px] text-[#789083]">{formatFileSize(downloadTransfer)} downloaded · {formatRate(downloadSpeed)}</p>}
            </div>
            <div className="min-w-0 space-y-1">
                <div className="flex items-center justify-between gap-2 text-[10px] font-medium text-[#9ab5a5]">
                    <span>{uploadTotal > 0 && uploadTransfer >= uploadTotal ? "Finalizing upload" : "Upload"}</span><span className="font-mono tabular-nums">{uploadTotal > 0 ? displayPercent(uploadPercent) + "%" : "…"}</span>
                </div>
                <ProgressBar percent={uploadPercent} indeterminate={uploadTotal <= 0} fillClassName={UPLOAD_FILL}/>
                {uploadTotal > 0
                    ? <TransferDetails transfer={uploadTransfer} total={uploadTotal} status="uploading" inline speed={uploadSpeed} eta={uploadEta}/>
                    : <p className="font-mono text-[11px] text-[#789083]">{formatFileSize(uploadTransfer)} uploaded · {formatRate(uploadSpeed)}</p>}
            </div>
        </div> : showWaitingDownloadProgress ? <div className="ml-[23px] mt-1.5 min-w-0 space-y-1">
            <div className="flex items-center justify-between gap-2 text-[10px] font-medium text-[#9ab5a5]">
                <span>Download complete</span><span className="font-mono tabular-nums">{downloadTotal > 0 ? "100%" : "Done"}</span>
            </div>
            <ProgressBar percent={100} fillClassName={DOWNLOAD_FILL}/>
            {downloadTotal > 0
                ? <TransferDetails transfer={downloadTotal} total={downloadTotal} status="downloading" inline/>
                : <p className="font-mono text-[11px] text-[#789083]">{formatFileSize(downloadTransfer)} downloaded</p>}
        </div> : showPercent && <div className="ml-[23px] mt-1.5 min-w-0 space-y-1">
            <ProgressBar percent={status === "uploading" ? confirmedUploadPercent(transfer, size) : percent} indeterminate={size <= 0} fillClassName={downloading ? DOWNLOAD_FILL : UPLOAD_FILL}/>
            <div className="flex min-w-0 items-center justify-between gap-2">
                {size > 0
                    ? <TransferDetails transfer={transfer} total={size} status={status} inline
                        speed={downloading ? downloadSpeed : uploading ? uploadSpeed : 0}
                        eta={downloading ? downloadEta : uploading ? uploadEta : null}/>
                    : <span className="min-w-0 truncate font-mono text-[11px] text-[#789083]">
                        {formatFileSize(transfer)} transferred · {formatRate(downloading ? downloadSpeed : uploading ? uploadSpeed : 0)}
                    </span>}
                <span className="shrink-0 text-[11px] font-mono tabular-nums text-[#8ca296]">
                    {size > 0 ? `${displayPercent(status === "uploading" ? confirmedUploadPercent(transfer, size) : percent)}%` : "…"}
                </span>
            </div>
        </div>}
    </div>;
}

/* -------------------------------------------------------------------------- */
/*  Torrent progress panel (one per torrent inside a multi-link batch)        */

/* -------------------------------------------------------------------------- */

function TorrentLinkPanel({torrent, items, parentStatus, index}) {
    const torrentItems = Array.isArray(items) ? items : [];
    const previewFiles = Array.isArray(torrent?.files) ? torrent.files : [];
    const files = torrentItems.length ? torrentItems : previewFiles;
    const selectedCount = torrentItems.length;
    const has = (status) => torrentItems.some((item) => item.status === status);
    const isDownloaded = isItemDownloadComplete;
    const downloadedCount = torrentItems.filter(isDownloaded).length;
    const allComplete = selectedCount > 0 && torrentItems.every((item) => item.status === "completed");
    const hasError = has("error");
    const hasDownloading = torrentItems.some((item) =>
        ["downloading", "uploading"].includes(item.status) && !isDownloaded(item)
    );
    const hasUploading = has("uploading");

    const totalBytes = torrentItems.reduce((sum, item) => sum + getItemSize(item), 0);
    const downloadedBytes = torrentItems.reduce((sum, item) => {
        const size = getItemSize(item);
        return sum + (isDownloaded(item)
            ? size
            : Math.min(size || Number.MAX_SAFE_INTEGER, num(item.download_transfer ?? (item.status === "downloading" ? item.transfer : 0))));
    }, 0);
    const uploadedBytes = torrentItems.reduce((sum, item) => {
        const size = getItemSize(item);
        return sum + (item.status === "completed"
            ? size
            : Math.min(size || Number.MAX_SAFE_INTEGER, num(item.upload_transfer ?? (item.status === "uploading" ? item.transfer : 0))));
    }, 0);
    const downloadPercent = totalBytes > 0 ? Math.min(100, downloadedBytes * 100 / totalBytes) : 0;
    const uploadPercent = confirmedUploadPercent(uploadedBytes, totalBytes, allComplete);
    const downloadSpeed = torrentItems.reduce((sum, item) => sum + num(item.download_speed), 0);
    const uploadSpeed = torrentItems.reduce((sum, item) => sum + num(item.upload_speed), 0);
    const downloadEta = totalBytes > downloadedBytes && downloadSpeed > 0
        ? (totalBytes - downloadedBytes) / downloadSpeed
        : null;
    const uploadEta = totalBytes > uploadedBytes && uploadSpeed > 0
        ? (totalBytes - uploadedBytes) / uploadSpeed
        : null;

    let status;
    if (hasError) status = "Some files failed";
    else if (allComplete) status = "Completed";
    else if (hasDownloading && hasUploading) status = "Downloading + uploading";
    else if (hasUploading) status = "Uploading";
    else if (hasDownloading) status = "Downloading";
    else if (has("downloaded") || has("waiting_upload")) status = "Downloaded, waiting to upload";
    else if (parentStatus === "cancelled") status = "Cancelled";
    else if (selectedCount) status = "Queued";
    else if (parentStatus === "queued") status = `${previewFiles.length} files available`;
    else status = "Awaiting selection";

    const statusTone = hasError ? TEXT.danger : allComplete ? TEXT.success : TEXT.muted;
    const title = String(torrent?.name || `Torrent ${index + 1}`);

    return <section className="min-w-0 overflow-hidden rounded-lg border border-[#293b30] bg-black/10">
        <header className="flex min-w-0 items-start gap-2.5 bg-[#151d18]/70 px-3 py-2.5">
            <Icon name="folder_zip" className="mt-0.5 text-[18px] text-[#3ecf8e]"/>
            <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-[#e8f0eb]" title={title}>{title}</p>
                <p className={`mt-0.5 text-[13px] ${statusTone}`} title={String(torrent?.link || "")}>
                    {status}{selectedCount ? `, ${downloadedCount} of ${selectedCount} files downloaded` : ""}
                </p>
            </div>
        </header>
        {selectedCount > 0 && <div className="space-y-2 border-b border-[#293b30] px-3 py-2.5">
            <div className="space-y-1">
                <div className="flex items-center justify-between gap-2 text-[10px] text-[#9ab5a5]">
                    <span>Downloaded</span><span className="font-mono tabular-nums">{formatFileSize(downloadedBytes)} / {formatFileSize(totalBytes)} · {displayPercent(downloadPercent)}%</span>
                </div>
                <ProgressBar percent={downloadPercent} fillClassName={DOWNLOAD_FILL}/>
                {totalBytes > 0 && <TransferDetails transfer={downloadedBytes} total={totalBytes}
                    status="downloading" inline speed={downloadSpeed} eta={downloadEta}/>}
            </div>
            <div className="space-y-1">
                <div className="flex items-center justify-between gap-2 text-[10px] text-[#9ab5a5]">
                    <span>Uploaded</span><span className="font-mono tabular-nums">{formatFileSize(uploadedBytes)} / {formatFileSize(totalBytes)} · {displayPercent(uploadPercent)}%</span>
                </div>
                <ProgressBar percent={uploadPercent} fillClassName={UPLOAD_FILL}/>
                {totalBytes > 0 && <TransferDetails transfer={uploadedBytes} total={totalBytes}
                    status="uploading" inline speed={uploadSpeed} eta={uploadEta}/>}
            </div>
        </div>}
        <div className="space-y-0.5 p-1.5">
            {files.length ? files.map((file, i) => <ItemRow key={`${file.file_index ?? file.index ?? getFileName(file)}-${i}`}
                                                            item={file}
                                                            metricKey={`torrent:${torrent?.link || title}:${file.file_index ?? file.index ?? i}`}
                                                            status={String(file.status || (selectedCount ? "queued" : "available"))}/>) :
                <p className="px-2 py-2 text-[12px] text-[#8ca296]">Waiting for torrent file selection.</p>}
        </div>
    </section>;
}

/* -------------------------------------------------------------------------- */
/*  Torrent import workflow (kept out of the component)                       */

/* -------------------------------------------------------------------------- */

function patchBatch(token, jobId, body) {
    return fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}`, {
        method: "PATCH", headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"}, body: JSON.stringify(body),
    });
}

function mergeTorrentProgress(items, owns, progressItems) {
    const byIndex = new Map(progressItems.map((p) => [Number(p.file_index), p]));
    return items.map((item) => {
        if (!owns(item)) return item;

        // The API reports paths relative to the torrent root while the picker stores the
        // full path. Match by stable file index first, then normalize both names as fallback.
        const p = byIndex.get(Number(item.file_index)) || progressItems.find((candidate) =>
            normalizePath(candidate.name).toLowerCase() === normalizePath(item.path || item.name).toLowerCase() ||
            getFileName(candidate) === getFileName(item)
        );
        if (!p) return item;

        const status = String(p.status || "downloading");
        const message = status === "downloaded"
            ? "Downloaded · waiting to upload"
            : status === "downloading"
                ? "Downloading"
                : String(p.message || item.message || (status === "uploading" ? "Uploading" : status));
        return {
            ...item,
            status,
            message,
            transfer: num(p.transfer),
            total: num(p.total) || num(item.size),
            download_transfer: num(p.download_transfer ?? p.transfer),
            download_total: num(p.download_total ?? p.total) || num(item.size),
            download_complete: typeof p.download_complete === "boolean" ? p.download_complete : item.download_complete,
            download_speed: num(p.download_speed),
            download_eta: nullableMetric(p.download_eta, MAX_REASONABLE_ETA_SECONDS),
            upload_transfer: num(p.upload_transfer),
            upload_total: num(p.upload_total ?? p.total) || num(item.size),
            upload_speed: num(p.upload_speed),
            upload_eta: nullableMetric(p.upload_eta, MAX_REASONABLE_ETA_SECONDS),
        };
    });
}

/**
 * Starts each selected torrent in queue order and waits for it to finish before the next,
 * keeping storage uploads sequential. `onStarted` fires once the batch is persisted so the
 * caller can dismiss the picker while the import continues.
 */
async function runTorrentImport(job, selection, onStarted) {
    const token = getToken();
    if (!token) throw new Error("Your session has expired.");

    const torrents = Array.isArray(job.torrentFiles) ? job.torrentFiles : [];
    if (torrents.length !== 1) {
        throw new Error("Import one directory, playlist or torrent per task.");
    }
    const source = torrents[0];
    const isHttpDirectory = source.sourceType === "http-directory";
    const isPlaylist = source.sourceType === "youtube-playlist";
    const sourceLabel = isHttpDirectory ? "HTTP directory" : isPlaylist ? "YouTube playlist" : "torrent";

    const selectedFor = (torrent, i) => selection[getTorrentKey(torrent, i)] || [];
    const patch = async (body) => {
        const response = await patchBatch(token, job.jobId, body);
        if (!response.ok) {
            const payload = await response.json().catch(() => ({}));
            throw new Error(payload.detail || `Could not update import task (HTTP ${response.status}).`);
        }
        return response;
    };
    const totalFiles = torrents.reduce((count, torrent, i) => count + selectedFor(torrent, i).length, 0);
    if (totalFiles === 0) throw new Error(`Select at least one file from the ${sourceLabel}.`);

    let items = torrents.flatMap((torrent, i) => torrent.files
        .filter((file) => selectedFor(torrent, i).includes(Number(file.index)))
        .map((file) => ({
            name: isHttpDirectory ? normalizePath(file.path) || getFileName(file) : getFileName(file),
            size: Number(file.size) || 0,
            status: "queued",
            message: "Queued",
            torrent_link: torrent.link,
            torrent_index: Number(torrent.queueIndex ?? i),
            file_index: Number(file.index),
            path: file.path,
        })));

    await patch({
        status: "uploading",
        message: `Starting ${sourceLabel} download for ${totalFiles} selected file${totalFiles === 1 ? "" : "s"}`,
        items,
        total_items: totalFiles,
        completed_items: 0,
        current_name: items[0]?.name || "",
    });

    for (const [i, torrent] of torrents.entries()) {
        const selected = selectedFor(torrent, i);
        if (!selected.length) continue;

        const owns = (item) => belongsToTorrent(item, torrent, i);
        const updateOwn = (fn) => {
            items = items.map((item) => owns(item) ? fn(item) : item);
        };
        const firstName = items.find(owns)?.name || "Unnamed file";

        updateOwn((item) => ({...item, status: "downloading", message: `Downloading ${item.name}`}));
        await patch({items, current_name: firstName, message: `Downloading ${firstName}`});

        const params = new URLSearchParams({
            link: torrent.link, directory: job.directory, batch_id: job.jobId, selected_files: JSON.stringify(selected),
        });
        const request = {method: "POST", headers: {Authorization: `Bearer ${token}`}};
        if (isPlaylist) {
            // Large playlists must not put thousands of selections in the URL.
            params.delete("selected_files");
            request.headers["Content-Type"] = "application/json";
            request.body = JSON.stringify({
                selected_files: selected,
                selected_videos: torrent.files
                    .filter((file) => selected.includes(Number(file.index)))
                    .map((file) => [Number(file.index), file.video_id]),
            });
        }
        const response = await fetch(`${API_URL}/auth/upload-link?${params}`, request);
        if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            throw new Error(body.detail || `Could not start ${firstName}`);
        }
        const {job_id: importJobId} = await response.json();
        await patch({current_job_id: importJobId, current_name: firstName, message: `Importing ${firstName}`});

        // Keep the picker open until the backend has accepted the child job and its ID
        // has been recorded. A failed request can then be corrected and retried without
        // leaving an orphaned, terminal-looking batch in the tray.
        onStarted();

        while (true) {
            const statusResponse = await fetch(`${API_URL}/public/upload/${encodeURIComponent(importJobId)}/status`, {
                headers: {Authorization: `Bearer ${token}`}, cache: "no-store",
            });
            if (!statusResponse.ok) {
                const err = await statusResponse.json().catch(() => ({}));
                const message = `Could not check status for ${firstName}: ${err.detail || err.message || `HTTP ${statusResponse.status}`}`;
                const failure = new Error(message);
                if (statusResponse.status === 401 || statusResponse.status === 403 || statusResponse.status === 404) {
                    failure.terminalStatus = "error";
                }
                throw failure;
            }
            const jobStatus = await statusResponse.json();

            // Playlist item snapshots are authoritative on the backend. Avoid
            // racing the batch poller with a lossy client-side progress PATCH.
            if (!isPlaylist && Array.isArray(jobStatus.torrent_items) && jobStatus.torrent_items.length) {
                items = mergeTorrentProgress(items, owns, jobStatus.torrent_items);
                const own = items.filter(owns);
                const active = own.find((item) => item.status === "downloading" || item.status === "uploading") || own.find((item) => item.status === "downloaded") || own[0];
                const activeName = active?.name || firstName;
                const progressPatch = await patch({items, current_name: activeName, message: `${active?.message || "Processing"}: ${activeName}`});
                if (!progressPatch.ok) {
                    throw new Error(`${sourceLabel} is running, but its progress could not be saved (HTTP ${progressPatch.status}).`);
                }
            }

            if (jobStatus.status === "completed") break;
            if (jobStatus.status === "cancelled" || jobStatus.status === "error") {
                const failure = new Error(jobStatus.message || `${firstName} failed`);
                failure.terminalStatus = jobStatus.status;
                throw failure;
            }
            await new Promise((resolve) => window.setTimeout(resolve, TORRENT_STATUS_POLL_MS));
        }

        if (isPlaylist) return; // Backend reconciles the final selected-video snapshot.
        updateOwn((item) => {
            const size = Number(item.size) || Number(item.total) || 0;
            return {...item, status: "completed", message: "Completed", transfer: size, total: size,
                upload_transfer: size, upload_total: size, download_transfer: size,
                download_total: size, download_complete: true, download_speed: 0,
                upload_speed: 0, download_eta: null, upload_eta: null};
        });
        const completedPatch = await patch({
            items,
            completed_items: items.filter((item) => item.status === "completed").length,
            current_name: items.find(owns)?.name || firstName,
            message: `Completed ${firstName}`,
        });
        if (!completedPatch.ok) throw new Error(`File finished, but completion state could not be saved (HTTP ${completedPatch.status}).`);
    }

    const final = await patch({status: "completed", message: `All selected ${sourceLabel} files uploaded`, completed_items: items.length});
    if (!final.ok) throw new Error("Files finished, but task status could not be saved.");
}

/* -------------------------------------------------------------------------- */
/*  File-selection dialog                                                     */

/* -------------------------------------------------------------------------- */

function TorrentSelectionDialog({job, torrentIndex, selection, starting, error, onToggle, onSetAll, onClose, onNext, onStart}) {
    const dialogRef = useRef(null);
    const startRef = useRef(null);

    const torrents = job.torrentFiles;
    const torrent = torrents[torrentIndex];
    const key = getTorrentKey(torrent, torrentIndex);
    const selected = new Set(selection[key] || []);
    const isLast = torrentIndex >= torrents.length - 1;
    const selectedSize = torrent.files.reduce((sum, file) => selected.has(Number(file.index)) ? sum + num(file.size) : sum, 0);
    const nothingSelected = torrents.every((t, i) => !(selection[getTorrentKey(t, i)] || []).length);
    const allSelected = selected.size === torrent.files.length;

    // Move focus to the first file whenever a new torrent is shown.
    useEffect(() => {
        const firstRow = dialogRef.current?.querySelector(ROW_SELECTOR);
        (firstRow || dialogRef.current)?.focus();
    }, [torrentIndex]);

    function handleKeyDown(event) {
        const stop = () => {
            event.preventDefault();
            event.stopPropagation();
        };
        if (event.key === "Escape") {
            stop();
            if (!starting) onClose();
            return;
        }
        if (event.key === "Enter") {
            stop();
            if (!starting) startRef.current?.click();
            return;
        }

        const rows = Array.from(dialogRef.current?.querySelectorAll(ROW_SELECTOR) || []);
        if (!rows.length) return;
        const current = rows.indexOf(document.activeElement);

        if (event.key === "ArrowDown") {
            stop();
            rows[current < 0 ? 0 : Math.min(rows.length - 1, current + 1)]?.focus();
        } else if (event.key === "ArrowUp") {
            stop();
            rows[current < 0 ? rows.length - 1 : Math.max(0, current - 1)]?.focus();
        } else if ((event.key === " " || event.code === "Space") && current >= 0) {
            stop();
            rows[current].click();
        }
    }

    return <div className="fixed inset-0 z-[160] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
        <section ref={dialogRef} tabIndex={-1} onKeyDown={handleKeyDown} role="dialog" aria-modal="true" aria-labelledby="torrent-selection-title"
                 className="flex max-h-[min(88dvh,54rem)] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-[#303b34] bg-[#111713] shadow-2xl shadow-black/50 outline-none">
            <header className="flex items-start justify-between gap-3 border-b border-[#29362e] px-5 py-4">
                <div className="min-w-0">
                    {torrents.length > 1 && <p className="text-xs text-[#3ecf8e]">{torrent.sourceType === "http-directory" ? "Directory" : "Torrent"} {torrentIndex + 1} of {torrents.length}</p>}
                    <h2 id="torrent-selection-title" className="mt-1 truncate text-base font-medium text-[#e8f0eb]"
                        title={torrent.name}>{torrent.name}</h2>
                    <p className="mt-1 text-xs text-[#8ca296]">
                        {torrent.sourceType === "youtube-playlist" ? "Choose videos to upload into a folder named after the playlist" : "Choose which files to download"}{torrents.length > 1 ? ". The next source opens when you continue." : "."}
                    </p>
                </div>
                <button type="button" disabled={starting} onClick={onClose} aria-label="Close file selection"
                        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-[#9bbba7] transition-colors hover:bg-white/5 hover:text-white disabled:cursor-not-allowed disabled:opacity-50">
                    <Icon name="close" className="text-[18px]"/>
                </button>
            </header>

            <div className="flex items-center justify-between gap-3 border-b border-[#29362e] bg-[#151d18] px-5 py-2 text-xs">
                <span className="tabular-nums text-[#8ca296]">
                    {selected.size} of {torrent.files.length} selected{selected.size && torrent.sourceType !== "youtube-playlist" ? `, ${formatFileSize(selectedSize)}` : ""}
                </span>
                <button type="button" onClick={() => onSetAll(key, allSelected ? [] : torrent.files.map((f) => Number(f.index)))}
                        className="rounded px-2 py-1 font-medium text-[#9be8bd] transition-colors hover:bg-white/5">
                    {allSelected ? "Clear all" : "Select all"}
                </button>
            </div>

            <div className="upload-tray-scrollbar min-h-0 flex-1 divide-y divide-[#222d26] overflow-y-auto">
                {torrent.files.map((file) => {
                    const checked = selected.has(Number(file.index));
                    const name = torrent.sourceType === "http-directory"
                        ? normalizePath(file.path) || getFileName(file)
                        : getFileName(file);
                    return <div key={`${torrent.link}-${file.index}`} data-torrent-file-row="true" role="checkbox" aria-checked={checked} tabIndex={0}
                                onClick={() => onToggle(key, file.index)}
                                className={`group grid cursor-pointer select-none grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-5 py-2.5 transition-colors motion-reduce:transition-none hover:bg-[#19231c] focus:outline focus:outline-1 focus:-outline-offset-2 focus:outline-[#3ecf8e]/60 ${checked ? "bg-[#3ecf8e]/[0.04]" : ""}`}>
                        <span className="flex min-w-0 items-center gap-3">
                            <Icon name={checked ? "check_box" : "check_box_outline_blank"}
                                  className={`text-[19px] ${checked ? TEXT.success : "text-[#5f7567] group-hover:text-[#9bbba7]"}`}
                                  style={checked ? {fontVariationSettings: "'FILL' 1"} : undefined}/>
                            <span className={`min-w-0 flex-1 break-words text-sm ${checked ? "text-[#f3f7f4]" : "text-[#b9c7be]"}`}
                                  title={name}>{name}</span>
                        </span>
                        <span className="shrink-0 font-mono text-xs tabular-nums text-[#7f9586]">{torrent.sourceType === "youtube-playlist" ? (Number(file.duration) > 0 ? `${Math.floor(Number(file.duration) / 60)}:${String(Math.floor(Number(file.duration) % 60)).padStart(2, "0")}` : "Size unknown") : formatFileSize(Number(file.size) || 0)}</span>
                    </div>;
                })}
            </div>

            {error && <p role="alert" className="border-t border-[#29362e] px-5 py-3 text-xs text-[#ff7278]">{error}</p>}

            <footer className="flex items-center justify-between gap-3 border-t border-[#29362e] px-5 py-3.5">
                <div className="ml-auto flex items-center gap-2">
                    <button type="button" disabled={starting} onClick={onClose}
                            className="rounded-md border border-[#713b3d] bg-[#3a1c20] px-3.5 py-2 text-xs font-medium text-[#ff9298] transition-colors hover:border-[#a94a50] hover:bg-[#512329] disabled:cursor-not-allowed disabled:opacity-50">
                        Cancel
                    </button>
                    <button ref={startRef} type="button" disabled={starting || (isLast && nothingSelected)} onClick={isLast ? onStart : onNext}
                            className="rounded-md border border-[#2e8058] bg-[#17643d] px-4 py-2 text-xs font-medium text-white transition-colors hover:bg-[#1d794a] disabled:cursor-not-allowed disabled:opacity-50">
                        {starting ? "Starting…" : isLast ? "Start download" : "Next source"}
                    </button>
                </div>
            </footer>
        </section>
    </div>;
}

/* -------------------------------------------------------------------------- */
/*  One tray row per upload batch                                             */

/* -------------------------------------------------------------------------- */

function describeJob(job) {
    const isComplete = job.status === "completed";
    const isError = job.status === "error";
    const isCancelled = job.status === "cancelled";
    const isQueued = job.status === "queued";
    const isPaused = job.status === "paused";
    const isActive = isQueued || job.status === "uploading" || isPaused;

    const items = Array.isArray(job.items) ? job.items : [];
    const torrents = Array.isArray(job.torrentFiles) ? job.torrentFiles : [];
    const itemCount = Number(job.totalItems) || items.length || 0;
    const singleItem = itemCount === 1 ? items[0] : null;
    const rawItemName = String(singleItem?.name || "");
    const rawCurrentName = String(job.currentName || "");
    const sourceIsYouTube = isYouTubeUrl(rawItemName) || isYouTubeUrl(rawCurrentName);

    const currentName = leafOf(rawCurrentName);
    const usableCurrent = currentName && !isUnresolvedName(rawCurrentName, sourceIsYouTube) ? currentName : "";
    const singleName = singleItem ? getFileName(singleItem) : "";
    const usableItem = singleName && !isUnresolvedName(rawItemName, sourceIsYouTube) ? singleName : "";
    // A link may be cancelled before its metadata resolves. At that point the
    // backend can only know the URL's final path segment (for example, "view"),
    // which is an endpoint name, not the imported file's name. Do not promote
    // those generic segments over the stable batch title.
    const usableSingleName = singleName && !isUnresolvedName(singleName, sourceIsYouTube) ? singleName : "";
    const torrentName = String(torrents[0]?.name || "").trim();
    const firstItemName = items.length ? getFileName(items[0]) : "";
    const usableFirstItemName = firstItemName && !isUnresolvedName(firstItemName, sourceIsYouTube) ? firstItemName : "";
    // Use the torrent's root name as the parent heading. The current child filename
    // belongs in its per-file row, not in the task title.
    const title = torrentName
        || (singleItem
            ? usableCurrent || usableItem || (sourceIsYouTube ? "YouTube video" : usableSingleName || job.name || "Upload task")
            : job.kind === "link"
                ? usableCurrent || usableFirstItemName || job.name || "Upload task"
                : job.name || "Upload task");

    /*
     * Prefer item-level byte counts when available. This gives multi-file tasks a
     * true whole-task byte total rather than showing only the current child's size.
     * Torrent tasks use the same aggregation so their parent counter agrees with
     * the nested per-file progress panels.
     */
    const hasTorrentItems = items.length > 0 && (
        torrents.length > 0 || job.ingestionType === "google_drive_folder" || (job.ingestionType === "http_directory" || job.ingestionType === "youtube_playlist")
    );
    const allItemSizesKnown = items.length > 0 && items.every((item) => (num(item.size) || num(item.total)) > 0);
    const hasDetailedItems = allItemSizesKnown;
    const itemTotal = hasDetailedItems ? items.reduce((sum, item) => sum + (num(item.size) || num(item.total)), 0) : 0;

    // Each torrent file is uploaded as soon as it finishes downloading. During
    // storage upload, count completed files plus the bytes transferred for the
    // currently uploading file; do not count a fully downloaded-but-not-yet-stored
    // file as completed upload progress.
    const torrentUploadPhase = hasTorrentItems && items.some((item) => item.status === "uploading" || item.status === "completed");
    const itemTransfer = hasDetailedItems ? items.reduce((sum, item) => {
        const size = num(item.size) || num(item.total);
        let transferred;
        if (item.status === "completed") {
            transferred = size;
        } else if (torrentUploadPhase && hasTorrentItems) {
            transferred = item.status === "uploading" ? num(item.transfer) : 0;
        } else {
            transferred = num(item.transfer);
        }
        return sum + (size > 0 ? Math.min(size, transferred) : transferred);
    }, 0) : 0;
    const total = hasTorrentItems ? (allItemSizesKnown ? itemTotal : 0) : itemTotal > 0 ? itemTotal : num(job.total);
    const transfer = itemTotal > 0 ? Math.min(itemTotal, itemTransfer) : num(job.transfer);

    // Torrent files move through two independent phases. Once a file is uploading,
    // its torrent download is already complete, while item.transfer now reports
    // bytes uploaded to storage. Calculate each whole-task bar from that distinction.
    const torrentDownloadTransfer = hasTorrentItems ? items.reduce((sum, item) => {
        const size = num(item.size) || num(item.total);
        const status = String(item.status || "queued");
        // An uploading row may still be downloading. The explicit completion flag
        // takes precedence over the coarse status; count only bytes actually received.
        const downloaded = isItemDownloadComplete(item)
            ? size
            : ["downloading", "uploading"].includes(status)
                ? num(item.download_transfer ?? (status === "downloading" ? item.transfer : 0))
                : 0;
        return sum + (size > 0 ? Math.min(size, downloaded) : downloaded);
    }, 0) : 0;
    const torrentUploadTransfer = hasTorrentItems ? items.reduce((sum, item) => {
        const size = num(item.size) || num(item.total);
        const status = String(item.status || "queued");
        const uploaded = status === "completed" ? size : status === "uploading" ? num(item.upload_transfer ?? item.transfer) : 0;
        return sum + (size > 0 ? Math.min(size, uploaded) : uploaded);
    }, 0) : 0;
    const torrentDownloadPercent = isComplete ? 100 : total > 0
        ? Math.max(0, Math.min(100, torrentDownloadTransfer * 100 / total))
        : itemCount > 0
            ? items.reduce((sum, item) => {
                const status = String(item.status || "queued");
                if (isItemDownloadComplete(item)) return sum + 1;
                if (!["downloading", "uploading"].includes(status)) return sum;

                // Folder entries can lack a size until Google Drive starts sending
                // the file. Use live byte progress whenever a denominator is known;
                // otherwise represent an active download (including concurrent upload)
                // as in progress rather than leaving the whole folder at 0% until it finishes.
                const size = num(item.download_total) || num(item.total) || num(item.size);
                if (size <= 0) return sum + (job.ingestionType === "youtube_playlist" ? 0 : 0.5);
                const downloaded = Math.max(0, num(item.download_transfer ?? item.transfer));
                return sum + Math.min(0.99, downloaded / size);
            }, 0) * 100 / itemCount
            : 0;
    const torrentUploadPercent = isComplete ? 100 : total > 0
        ? confirmedUploadPercent(torrentUploadTransfer, total, isComplete)
        : itemCount > 0
            ? items.reduce((sum, item) => {
                const status = String(item.status || "queued");
                if (status === "completed") return sum + 1;
                if (status !== "uploading") return sum;

                const size = num(item.upload_total) || num(item.total) || num(item.size);
                if (size <= 0) return sum + 0.5;
                const uploaded = Math.max(0, num(item.upload_transfer ?? item.transfer));
                return sum + Math.min(0.99, uploaded / size);
            }, 0) * 100 / itemCount
            : 0;
    const hasExplicitItemProgress = hasDetailedItems && items.some((item) => item.progress !== undefined && item.progress !== null);
    const progressWeightedByItem = hasExplicitItemProgress ? items.reduce((sum, item) => {
        const size = num(item.size) || num(item.total);
        if (size <= 0) return sum;
        const itemPercent = item.status === "completed"
            ? 100
            : item.progress !== undefined && item.progress !== null
                ? Math.max(0, Math.min(100, num(item.progress)))
                : Math.max(0, Math.min(100, num(item.transfer) * 100 / size));
        return sum + size * itemPercent / 100;
    }, 0) : 0;
    // Ordinary file batches publish a backend-computed current fraction, while torrent
    // batches expose per-file byte counts. Prefer explicit pipeline progress when present.
    const rawPercent = hasExplicitItemProgress && itemTotal > 0
        ? progressWeightedByItem * 100 / itemTotal
        : itemTotal > 0 && hasTorrentItems
            ? transfer * 100 / itemTotal
            : Number(job.progress) || 0;
    const percent = isComplete ? 100 : Math.max(0, Math.min(99, rawPercent));

    const stage = job.kind === "link" ? formatLinkStage(job.message) : "";
    const stagePercent = total > 0 ? Math.max(0, Math.min(99, transfer * 100 / total)) : null;
    const stageText = stage ? `${stage}${stagePercent !== null && STAGES_WITH_PERCENT.has(stage) ? ` · ${stagePercent.toFixed(0)}%` : ""}` : "";
    // "Downloaded" means the source file is fully present locally. An item can
    // have status="uploading" while its source download is still in progress.
    const downloadedFromItems = hasTorrentItems
        ? items.filter(isItemDownloadComplete).length
        : Number(job.completedItems) || 0;
    const downloadedCount = Math.min(itemCount, downloadedFromItems);
    const finished = Math.min(itemCount, hasTorrentItems
        ? items.filter((item) => item.status === "completed").length
        : Number(job.completedItems) || 0);
    const itemsLabel = `${itemCount} items`;

    let statusText;
    if (isComplete) statusText = singleItem ? "Completed" : `Completed · ${itemsLabel}`;
    else if (isError) statusText = job.message || "Some items failed";
    else if (isCancelled) statusText = "Cancelled";
    else if (isPaused) statusText = "Paused";
    else if (isQueued) statusText = singleItem ? "Queued" : `Queued · ${itemsLabel}`;
    else if (hasTorrentItems) statusText = `${downloadedCount} of ${itemCount} downloaded`;
    else if (stageText) statusText = stageText;
    else if (singleItem) statusText = sourceIsYouTube ? "Processing video" : "Uploading";
    else statusText = `${finished} of ${itemCount} complete`;

    const tone = isError || isCancelled ? "danger" : isComplete ? "success" : "muted";
    const icon = isError ? "error" : isCancelled ? "cancel" : isComplete ? "check_circle" : isQueued ? "schedule" : "upload_file";
    const iconTone = tone === "muted" ? (isQueued ? TEXT.success : "text-[#779184]") : TEXT[tone];

    const reportedDownloadTransfer = num(job.downloadTransfer);
    const reportedDownloadTotal = hasTorrentItems
        ? (allItemSizesKnown ? num(job.downloadTotal) : 0)
        : num(job.downloadTotal);
    const reportedStorageTransfer = num(job.uploadTransfer ?? job.transfer);
    const reportedStorageTotal = hasTorrentItems
        ? (allItemSizesKnown ? (num(job.total) || total) : 0)
        : num(job.uploadTotal) || num(job.total) || total;

    // A normal browser file upload has two phases:
    // 0-50% is the browser sending bytes to this server, and 50-99.5% is the
    // the storage service accepting those bytes. Use that already-published item
    // progress to keep both bars accurate while the backend worker is waiting
    // for a storage queue slot or its first progress sample.
    const browserFileUpload = job.kind === "file" && Boolean(singleItem) && !hasTorrentItems;
    const combinedItemProgress = browserFileUpload && singleItem.progress != null
        ? Math.max(0, Math.min(99.5, num(singleItem.progress)))
        : null;
    const fallbackDownloadPercent = combinedItemProgress == null
        ? null
        : Math.min(100, combinedItemProgress * 2);
    const fallbackStoragePercent = combinedItemProgress == null
        ? null
        : Math.max(0, Math.min(100, (combinedItemProgress - 50) * 100 / 49.5));

    const downloadTotal = reportedDownloadTotal || (browserFileUpload ? num(singleItem.size) || num(singleItem.total) : 0);
    const downloadTransfer = reportedDownloadTransfer > 0 || combinedItemProgress == null
        ? reportedDownloadTransfer
        : downloadTotal * (fallbackDownloadPercent || 0) / 100;
    const downloadActive = Boolean(
        job.downloadActive
        || job.ingestionType === "google_drive_folder"
        || (job.ingestionType === "http_directory" || job.ingestionType === "youtube_playlist")
        || reportedDownloadTotal > 0
        || reportedDownloadTransfer > 0
        || browserFileUpload
        || /downloading and uploading file/i.test(String(job.message || ""))
    );
    const downloadPercent = reportedDownloadTransfer > 0 || fallbackDownloadPercent == null
        ? (reportedDownloadTotal > 0
            ? Math.max(0, Math.min(100, reportedDownloadTransfer * 100 / reportedDownloadTotal))
            : downloadTotal > 0
                ? Math.max(0, Math.min(100, downloadTransfer * 100 / downloadTotal))
                : 0)
        : fallbackDownloadPercent;

    const storageTotal = reportedStorageTotal || (browserFileUpload ? num(singleItem.size) || num(singleItem.total) : total);
    const storagePercent = isComplete ? 100 : job.uploadTransfer != null || reportedStorageTransfer > 0 || fallbackStoragePercent == null
        ? storageTotal > 0
            ? confirmedUploadPercent(reportedStorageTransfer, storageTotal, isComplete)
            : 0
        : Math.min(isComplete ? 100 : 99.9, fallbackStoragePercent);
    const storageTransfer = isComplete ? storageTotal : job.uploadTransfer != null || reportedStorageTransfer > 0 || fallbackStoragePercent == null
        ? reportedStorageTransfer
        : storageTotal * storagePercent / 100;

    return {
        isQueued, isActive, itemCount, title, statusText, statusTone: TEXT[tone], icon, iconTone, percent, transfer, total,
        hasTorrentItems, torrentDownloadTransfer, torrentUploadTransfer, torrentDownloadPercent, torrentUploadPercent,
        downloadTransfer, downloadTotal, downloadActive, downloadPercent, storageTransfer, storageTotal, storagePercent,
        downloadedCount, finished,
        downloadSpeed: num(job.downloadSpeed), uploadSpeed: num(job.uploadSpeed),
        downloadEta: job.downloadEta == null ? null : num(job.downloadEta),
        uploadEta: job.uploadEta == null ? null : num(job.uploadEta),
        sourceIsYouTube,
    };
}

/**
 * Render each browser-selected file as its own tray task while retaining the shared
 * batch ID for queue-level pause, cancellation, and dismissal actions.
 */
function expandBrowserFileQueue(job) {
    const items = Array.isArray(job.items) ? job.items : [];
    if (job.kind !== "file" || items.length === 0) return [job];
    const displayItems = items.map((sourceItem, index) => {
        const item = {...sourceItem};
        const rawStatus = String(item.status || "queued");
        let status = ["queued", "uploading", "paused", "completed", "error", "cancelled"].includes(rawStatus)
            ? rawStatus
            : rawStatus === "failed" ? "error" : rawStatus === "skipped" ? "cancelled" : "queued";

        if (Number(item.queue_position ?? job.queuePosition) > 0 && !["completed", "error", "cancelled"].includes(status)) status = "queued";
        if (status === "uploading" && job.status === "paused") status = "paused";
        if (job.status === "cancelled" && status === "queued") status = "cancelled";

        return {item, index, status};
    }).filter(({item}) => !item.dismissed);

    return displayItems.map(({item, index, status}, displayIndex) => {
        const size = num(item.size) || num(item.total);
        const itemProgress = status === "completed" ? 100 : item.progress == null ? 0 : Math.max(0, Math.min(100, num(item.progress)));
        const isCurrent = index === Number(job.currentIndex);
        const name = String(item.name || `File ${index + 1}`);

        // The batch-level counters describe only currentIndex. Copying them onto
        // every expanded file card makes queued siblings appear to be uploading
        // the active file's bytes. Keep storage metrics scoped to the active item.
        // Both bars represent progress against the original selected file size.
        // The backend's live upload_total is only the currently staged/received size,
        // so using it here incorrectly makes storage appear nearly 100% complete.
        const itemTotal = size || (isCurrent ? num(job.downloadTotal) || num(job.uploadTotal) || num(job.total) : 0);
        const itemCompleted = status === "completed";
        const itemDownloadTransfer = itemCompleted
            ? itemTotal
            : isCurrent
                ? Math.max(0, Math.min(itemTotal || Number.MAX_SAFE_INTEGER, num(job.downloadTransfer)))
                : Math.max(0, Math.min(itemTotal || Number.MAX_SAFE_INTEGER, num(item.download_transfer)));
        const rawItemUploadTransfer = itemCompleted
            ? itemTotal
            : isCurrent
                ? Math.max(0, Math.min(itemTotal || Number.MAX_SAFE_INTEGER, Math.max(num(job.uploadTransfer), num(job.transfer))))
                : Math.max(0, Math.min(itemTotal || Number.MAX_SAFE_INTEGER, num(item.upload_transfer ?? item.transfer)));
        // Storage cannot have accepted more bytes than the contiguous browser prefix
        // that was received and is eligible for upload. Clamp stale/ahead telemetry.
        const itemUploadTransfer = Math.min(itemDownloadTransfer, rawItemUploadTransfer);
        const itemUploadTotal = itemTotal;

        item.name = name;
        item.size = size;
        item.total = size;
        item.progress = itemProgress;
        item.status = status;

        return {
            ...job,
            displayKey: `${job.jobId}:file:${index}`,
            isBatchItem: true,
            isIndependentFile: items.length === 1,
            isBatchItemCurrent: isCurrent,
            isBatchItemLast: displayIndex === displayItems.length - 1,
            batchItemIndex: index,
            queuePosition: item.queue_position ?? job.queuePosition,
            name,
            status,
            message: String(item.message || (status === "completed" ? "Uploaded successfully" : status)),
            items: [item],
            totalItems: 1,
            completedItems: status === "completed" ? 1 : 0,
            currentIndex: 0,
            currentName: name,
            total: itemTotal,
            transfer: itemUploadTransfer,
            uploadTransfer: itemUploadTransfer,
            uploadTotal: itemUploadTotal,
            downloadTransfer: itemDownloadTransfer,
            downloadTotal: itemTotal,
            downloadActive: itemCompleted || isCurrent && Boolean(job.downloadActive || itemTotal > 0),
            downloadSpeed: isCurrent ? num(job.downloadSpeed) : 0,
            uploadSpeed: isCurrent ? num(job.uploadSpeed) : 0,
            downloadEta: isCurrent ? job.downloadEta : null,
            uploadEta: isCurrent ? job.uploadEta : null,
            progress: itemProgress,
            torrentFiles: [],
        };
    });
}

function UploadJobCard({job, onSelectFiles, onPause, onResume, onCancel, onCancelItem, cancelingItems, onDismiss}) {
    const {
        isQueued, isActive, itemCount, title, statusText, statusTone, icon, iconTone, percent, transfer, total,
        downloadedCount, finished, hasTorrentItems, torrentDownloadTransfer, torrentUploadTransfer, torrentDownloadPercent, torrentUploadPercent,
        downloadTransfer, downloadTotal, downloadActive, downloadPercent, storageTransfer, storageTotal, storagePercent,
        downloadSpeed, uploadSpeed, downloadEta, uploadEta, sourceIsYouTube,
    } = describeJob(job);
    const isDownloadingStage = /download/i.test(String(job.message || ""));
    const singleSpeed = isDownloadingStage ? downloadSpeed : uploadSpeed;
    const singleEta = isDownloadingStage ? downloadEta : uploadEta;
    // Browser file queues upload bytes in two internal stages, but should keep one
    // queue-level progress meter. Separate download/storage bars belong to link imports
    // that actually download a source before (or while) uploading it.
    // YouTube changes between video/audio download, merge, and storage upload
    // stages. It has one active byte-transfer phase at a time, not two concurrent
    // phases; do not mirror the current stage's byte counter onto both bars.
    const showConcurrentProgress = isActive
        && ["link", "copy"].includes(job.kind)
        && downloadActive
        && !hasTorrentItems
        && !sourceIsYouTube;
    const torrents = job.torrentFiles || [];
    const items = Array.isArray(job.items) ? job.items : [];
    const isYouTubePlaylist = job.ingestionType === "youtube_playlist" || torrents.some((source) => source.sourceType === "youtube-playlist");
    const playlistDownloading = items.some((item) => item.status === "downloading"
        && !String(item.message || "").toLowerCase().includes("merging")
        && num(item.download_transfer ?? item.transfer) > 0);
    const playlistUploading = items.some((item) => item.status === "uploading");
    const canPause = job.kind === "file"
        && (job.status === "uploading" || job.status === "paused")
        && (!job.isBatchItem || job.isBatchItemCurrent);
    const canCancel = isActive && (
        !job.isBatchItem
        || job.isBatchItemCurrent
        || job.isBatchItem && job.status === "queued"
    );
    const waitingPosition = Number(job.queuePosition) > 0 && !["completed", "error", "cancelled"].includes(job.status) ? Number(job.queuePosition) : 0;
    const hasPicker = job.awaitingSelection === true && !waitingPosition && torrents.length === 1 && job.status === "queued" && ["torrent", "http-directory", "youtube-playlist"].includes(String(torrents[0]?.sourceType || "torrent"));

    return <article
        className="relative rounded-lg border border-[#212c25] bg-[#151d18]/50 px-3 py-2.5 transition-colors hover:border-[#2d4337] hover:bg-[#19231c]">
        <div className="flex min-w-0 items-start gap-2.5">
            <Icon name={icon} className={`mt-0.5 text-[19px] ${iconTone}`}/>

            <div className="min-w-0 flex-1">
                <div className="min-w-0 pr-20">
                    <p className="truncate text-[15px] font-medium text-[#f3f7f4]" title={title}>{title}</p>
                    <p className={`mt-0.5 truncate text-[13px] ${statusTone}`}
                       title={job.message}>{waitingPosition ? `Q${waitingPosition} · Waiting for disk space` : torrents.length > 1 && job.status === "queued" ? "Multiple-link imports are disabled. Submit one link per task." : statusText}</p>
                </div>

                {hasPicker && <button type="button" onClick={() => onSelectFiles(job)}
                                      className="mt-2 rounded-md border border-[#2e8058] bg-[#173c29] px-2.5 py-1.5 text-[12px] font-medium text-[#b0f0ca] transition-colors hover:bg-[#205538]">
                    Select files and start
                </button>}

                {waitingPosition ? null : job.isBatchItem ? <div className="mt-2.5 min-w-0 space-y-2.5">
                    <div className="min-w-0 space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#a9d8bb]">Downloaded</span>
                            <span className="font-mono tabular-nums text-[#c5d8cc]">{downloadPercent.toFixed(1)}%</span>
                        </div>
                        <ProgressBar percent={downloadPercent} muted={isQueued} fillClassName={DOWNLOAD_FILL}/>
                        {downloadTotal > 0
                            ? <TransferDetails transfer={downloadTransfer} total={downloadTotal} status="downloading" inline
                                               speed={downloadSpeed} eta={downloadEta}/>
                            : <p className="text-[11px] text-[#789083]">Waiting for file size</p>}
                    </div>
                    <div className="min-w-0 space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#91c9ef]">Uploaded to storage</span>
                            <span className="font-mono tabular-nums text-[#c5d8e4]">{displayPercent(storagePercent)}%</span>
                        </div>
                        <ProgressBar
                            percent={storagePercent}
                            muted={isQueued}
                            fillClassName={UPLOAD_FILL}
                        />
                        {storageTotal > 0
                            ? <TransferDetails transfer={storageTransfer} total={storageTotal} status="uploading" inline
                                               speed={uploadSpeed} eta={uploadEta}/>
                            : <p className="text-[11px] text-[#789083]">Waiting for storage upload</p>}
                    </div>
                </div> : isActive && hasTorrentItems ? <div className="mt-2.5 min-w-0 space-y-2.5">
                    <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#a9d8bb]">Overall download</span>
                            <span className="font-mono tabular-nums text-[#c5d8cc]">{(isQueued ? 0 : torrentDownloadPercent).toFixed(1)}%</span>
                        </div>
                        <ProgressBar percent={isQueued ? 0 : torrentDownloadPercent} muted={isQueued} fillClassName={DOWNLOAD_FILL}/>
                        {total > 0
                            ? <TransferDetails
                                transfer={isQueued ? 0 : torrentDownloadTransfer}
                                total={total}
                                status="downloading"
                                inline
                                speed={isQueued ? 0 : downloadSpeed}
                                eta={isQueued ? null : downloadEta}
                            />
                            : <p className="text-[11px] tabular-nums text-[#789083]">
                                {downloadedCount} of {itemCount} files downloaded{(!isYouTubePlaylist || playlistDownloading) && ` · ${formatRate(downloadSpeed)} · ${formatEta(downloadEta)}`}
                            </p>}
                    </div>
                    <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#91c9ef]">Overall upload</span>
                            <span className="font-mono tabular-nums text-[#c5d8e4]">{displayPercent(isQueued ? 0 : torrentUploadPercent)}%</span>
                        </div>
                        <ProgressBar
                            percent={isQueued ? 0 : torrentUploadPercent}
                            muted={isQueued}
                            fillClassName={UPLOAD_FILL}
                        />
                        {total > 0
                            ? <TransferDetails
                                transfer={isQueued ? 0 : torrentUploadTransfer}
                                total={total}
                                status="uploading"
                                inline
                                speed={isQueued ? 0 : uploadSpeed}
                                eta={isQueued ? null : uploadEta}
                            />
                            : <p className="text-[11px] tabular-nums text-[#789083]">
                                {finished} of {itemCount} files uploaded{(!isYouTubePlaylist || playlistUploading) && ` · ${formatRate(uploadSpeed)} · ${formatEta(uploadEta)}`}
                            </p>}
                    </div>
                </div> : showConcurrentProgress ? <div className="mt-2.5 min-w-0 space-y-3">
                    <div className="min-w-0 space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#a9d8bb]">Downloading</span>
                            <span className="font-mono tabular-nums text-[#c5d8cc]">
                                {downloadTotal > 0 ? `${downloadPercent.toFixed(1)}%` : "In progress"}
                            </span>
                        </div>
                        <ProgressBar
                            percent={downloadPercent}
                            muted={isQueued}
                            indeterminate={downloadTotal <= 0}
                            fillClassName={DOWNLOAD_FILL}
                        />
                        {downloadTotal > 0
                            ? <TransferDetails transfer={downloadTransfer} total={downloadTotal} status="downloading" inline speed={downloadSpeed} eta={downloadEta}/>
                            : <p className="min-w-0 truncate text-[11px] tabular-nums text-[#789083]">
                                Downloaded {formatFileSize(downloadTransfer)} · {formatRate(downloadSpeed)}
                            </p>}
                    </div>
                    <div className="min-w-0 space-y-1">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[#91c9ef]">Uploading to storage</span>
                            <span className="font-mono tabular-nums text-[#c5d8e4]">
                                {storageTotal > 0 ? `${displayPercent(storagePercent)}%` : "Preparing"}
                            </span>
                        </div>
                        <ProgressBar
                            percent={storagePercent}
                            muted={isQueued}
                            indeterminate={storageTotal <= 0}
                            fillClassName={UPLOAD_FILL}
                        />
                        {storageTotal > 0
                            ? <TransferDetails transfer={storageTransfer} total={storageTotal} status="uploading" inline speed={uploadSpeed} eta={uploadEta}/>
                            : <p className="text-[11px] tabular-nums text-[#789083]">Uploaded {formatFileSize(storageTransfer)} · {formatRate(uploadSpeed)}</p>}
                    </div>
                </div> : isActive && <div className="mt-2.5 min-w-0 space-y-1">
                    <ProgressBar percent={isQueued ? 0 : percent} muted={isQueued} fillClassName={job.kind === "file" || !isDownloadingStage ? UPLOAD_FILL : DOWNLOAD_FILL}/>
                    <div className="flex min-w-0 items-center justify-between gap-2">
                        {!isQueued && <TransferDetails transfer={transfer} total={total}
                                                       status={job.status === "completed" ? "completed" : (/download/i.test(String(job.message || "")) ? "downloading" : "uploading")}
                                                       inline speed={singleSpeed} eta={singleEta}/>}
                        <span className="shrink-0 text-right font-mono text-[12px] tabular-nums text-[#8ca296]">
                            {isQueued ? "Waiting" : `${percent.toFixed(1)}%`}
                        </span>
                    </div>
                </div>}


                {!waitingPosition && (torrents.length > 0 || job.ingestionType === "google_drive_folder" || (job.ingestionType === "http_directory" || job.ingestionType === "youtube_playlist")) && itemCount > 1 && items.length > 0 && <div className="mt-2.5 space-y-0.5 rounded-lg border border-[#29362e] bg-black/10 p-1.5">
                    {items.map((item, i) => {
                        const itemStatus = String(item.status || "queued");
                        const terminal = ["completed", "error", "failed", "cancelled", "skipped"].includes(itemStatus);
                        const itemIndex = i;
                        const canCancelFile = !job.isBatchItem && !terminal
                            && ["queued", "waiting_slot", "connecting", "downloading", "downloaded", "waiting_upload", "uploading"].includes(itemStatus);
                        return <ItemRow
                            key={`${getFileName(item)}-${i}`}
                            item={item}
                            status={itemStatus}
                            isYouTubePlaylist={isYouTubePlaylist}
                            canCancel={canCancelFile}
                            canceling={Boolean(cancelingItems?.has(itemIndex))}
                            onCancel={() => onCancelItem?.(itemIndex)}
                            defaultDownloadSpeed={i === Number(job.currentIndex) ? downloadSpeed : 0}
                            defaultUploadSpeed={i === Number(job.currentIndex) ? uploadSpeed : 0}
                            defaultDownloadEta={i === Number(job.currentIndex) ? downloadEta : null}
                            defaultUploadEta={i === Number(job.currentIndex) ? uploadEta : null}
                        />;
                    })}
                </div>}
            </div>

        </div>

        <div className="absolute right-3 top-2.5 flex items-center gap-1">
            {canPause && <>
                {job.status === "paused"
                    ? <button type="button" onClick={() => onResume?.(job.jobId)}
                              className="flex h-7 w-7 items-center justify-center rounded-md border border-transparent text-[#83cfa0] transition-colors hover:border-[#2e8058]/60 hover:bg-[#173c29]/70 hover:text-[#c8f8d7] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#3ecf8e]"
                              title="Resume upload" aria-label={`Resume upload ${job.name}`}>
                        <Icon name="play_arrow" className="text-[18px]"/>
                      </button>
                    : <button type="button" onClick={() => onPause?.(job.jobId)}
                              className="flex h-7 w-7 items-center justify-center rounded-md border border-transparent text-[#83cfa0] transition-colors hover:border-[#2e8058]/60 hover:bg-[#173c29]/70 hover:text-[#c8f8d7] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#3ecf8e]"
                              title="Pause upload" aria-label={`Pause upload ${job.name}`}>
                        <Icon name="pause" className="text-[18px]"/>
                      </button>}
            </>}
            {canCancel && <button type="button"
                    onClick={() => onCancel(job.jobId, job.isBatchItem && !job.isIndependentFile ? job.batchItemIndex : null)}
                    className={iconBtnDanger}
                    title={job.isBatchItem ? "Cancel this file and continue the queue" : "Cancel this copy/upload task"}
                    aria-label={job.isBatchItem ? `Cancel file ${job.name} and continue queue` : `Cancel upload task ${job.name}`}>
                <Icon name="close" className="text-[17px]"/>
            </button>}
            {!isActive && (!job.isBatchItem || job.isBatchItemLast) && <button type="button" onClick={() => onDismiss(job.jobId)} className={iconBtn}
                                  title="Remove task from tray" aria-label={`Remove upload task ${job.name}`}>
                <Icon name="close" className="text-[16px]"/>
            </button>}
        </div>
    </article>;
}

/* -------------------------------------------------------------------------- */
/*  Tray                                                                      */
/* -------------------------------------------------------------------------- */

export default function UploadJobsTray({
    uploadJobs = [],
    cancelUploadJob,
    pauseUploadJob,
    resumeUploadJob,
    dismissUploadJob,
    clearAllUploadJobs,
    fullscreen = false,
    hidden = false,
    onMinimize,
}) {
    const navigate = useNavigate();
    const location = useLocation();
    const [maximized, setMaximized] = useState(false);
    const [minimized, setMinimized] = useState(false);
    const trayMaximized = fullscreen || maximized;
    const trayRef = useRef(null);
    const trayDragRef = useRef(null);
    const suppressMinimizedClickRef = useRef(false);
    const [dockPosition, setDockPosition] = useState(readSavedTrayDock);
    const dockPositionRef = useRef(dockPosition);
    dockPositionRef.current = dockPosition;
    const [floatingPosition, setFloatingPosition] = useState(null);
    const [trayDragging, setTrayDragging] = useState(false);
    const returnTo = typeof location.state?.returnTo === "string" && /^\/home(?:\/|$)/.test(location.state.returnTo)
        ? location.state.returnTo
        : "/home";
    const [selectionJob, setSelectionJob] = useState(null); // non-null means the picker is open
    const [selection, setSelection] = useState({});         // torrentKey -> selected file indexes
    const [selectionIndex, setSelectionIndex] = useState(0);
    const [starting, setStarting] = useState(false);
    const [error, setError] = useState("");
    const [cancelingItems, setCancelingItems] = useState(() => new Map());
    const cancelQueuedUploadItem = async (jobId, itemIndex) => {
        const index = Number(itemIndex);
        if (!Number.isInteger(index)) return;
        setCancelingItems((current) => {
            const next = new Map(current);
            const pending = new Set(next.get(jobId) || []);
            pending.add(index);
            next.set(jobId, pending);
            return next;
        });
        try {
            await cancelUploadJob?.(jobId, index);
        } finally {
            setCancelingItems((current) => {
                const next = new Map(current);
                const pending = new Set(next.get(jobId) || []);
                pending.delete(index);
                if (pending.size) next.set(jobId, pending);
                else next.delete(jobId);
                return next;
            });
        }
    };
    const clearTasks = clearAllUploadJobs;
    // Batches that have already prompted automatically, so the frequent polling refresh
    // can't reopen a picker the user deliberately closed.
    const promptedRef = useRef(new Set());

    function handleTrayPointerDown(event) {
        if (fullscreen || trayMaximized || trayDragRef.current) return;
        if (event.pointerType === "mouse" && event.button !== 0) return;
        const interactiveTarget = event.target instanceof Element
            ? event.target.closest("button, a, input, select, textarea, [role='button']")
            : null;
        if (interactiveTarget && interactiveTarget !== event.currentTarget) return;

        const tray = trayRef.current;
        if (!tray) return;

        const rect = tray.getBoundingClientRect();
        trayDragRef.current = {
            pointerId: event.pointerId,
            startX: event.clientX,
            startY: event.clientY,
            grabX: event.clientX - rect.left,
            grabY: event.clientY - rect.top,
            left: rect.left,
            top: rect.top,
            active: false,
        };

        try {
            event.currentTarget.setPointerCapture(event.pointerId);
        } catch {
            // Pointer capture is unavailable in a few embedded WebView versions.
        }
    }

    function handleTrayPointerMove(event) {
        const drag = trayDragRef.current;
        const tray = trayRef.current;
        if (!drag || drag.pointerId !== event.pointerId || !tray || fullscreen || trayMaximized) return;

        if (!drag.active) {
            const deltaX = event.clientX - drag.startX;
            const deltaY = event.clientY - drag.startY;
            if (Math.hypot(deltaX, deltaY) < TRAY_DRAG_THRESHOLD_PX) return;

            drag.active = true;
            // Detach from its dock exactly where it was grabbed. The tray then
            // follows the pointer freely; docking is deliberately deferred to release.
            setFloatingPosition({left: drag.left, top: drag.top});
            setTrayDragging(true);
        }

        const rect = tray.getBoundingClientRect();
        const maxLeft = Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - rect.width - TRAY_EDGE_GAP_PX);
        const maxTop = Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - rect.height - TRAY_EDGE_GAP_PX);
        const left = clampTrayCoordinate(event.clientX - drag.grabX, TRAY_EDGE_GAP_PX, maxLeft);
        const top = clampTrayCoordinate(event.clientY - drag.grabY, TRAY_EDGE_GAP_PX, maxTop);

        drag.left = left;
        drag.top = top;
        setFloatingPosition({left, top});
        event.preventDefault();
    }

    function finishTrayDrag(event) {
        const drag = trayDragRef.current;
        if (!drag || event && drag.pointerId !== event.pointerId) return;

        trayDragRef.current = null;
        if (drag.active) {
            const tray = trayRef.current;
            const rect = tray?.getBoundingClientRect();
            if (rect) {
                const viewportWidth = window.innerWidth;
                const viewportHeight = window.innerHeight;
                const gaps = {
                    top: rect.top,
                    right: viewportWidth - rect.right,
                    bottom: viewportHeight - rect.bottom,
                    left: rect.left,
                };
                const edge = Object.keys(gaps).reduce((nearest, candidate) => (
                    gaps[candidate] < gaps[nearest] ? candidate : nearest
                ), "top");
                const maxLeft = Math.max(TRAY_EDGE_GAP_PX, viewportWidth - rect.width - TRAY_EDGE_GAP_PX);
                const maxTop = Math.max(TRAY_EDGE_GAP_PX, viewportHeight - rect.height - TRAY_EDGE_GAP_PX);
                const horizontalEdge = edge === "top" || edge === "bottom";
                const offset = horizontalEdge
                    ? clampTrayCoordinate(rect.left, TRAY_EDGE_GAP_PX, maxLeft)
                    : clampTrayCoordinate(rect.top, TRAY_EDGE_GAP_PX, maxTop);
                const target = {
                    left: edge === "left" ? TRAY_EDGE_GAP_PX
                        : edge === "right" ? maxLeft : offset,
                    top: edge === "top" ? TRAY_EDGE_GAP_PX
                        : edge === "bottom" ? maxTop : offset,
                };
                const nextDock = {edge, offset};

                dockPositionRef.current = nextDock;
                setDockPosition(nextDock);
                // Keep the tray in pixel coordinates for the settling animation.
                // Once the transition finishes, dock-derived coordinates match,
                // so switching back cannot cause a visual jump.
                setFloatingPosition(target);
                setTrayDragging(false);
                try {
                    window.localStorage.setItem(TRAY_DOCK_STORAGE_KEY, JSON.stringify(nextDock));
                } catch {
                    // The tray remains movable for this session when storage is unavailable.
                }

                if (minimized) {
                    suppressMinimizedClickRef.current = true;
                    window.setTimeout(() => {
                        suppressMinimizedClickRef.current = false;
                    }, 0);
                }
            }
        } else {
            setTrayDragging(false);
        }

        if (event) {
            try {
                if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                    event.currentTarget.releasePointerCapture(event.pointerId);
                }
            } catch {
                // Pointer capture may already have been released by the browser.
            }
        }
    }

    useEffect(() => {
        if (trayDragging || !floatingPosition) return undefined;
        const timeoutId = window.setTimeout(() => {
            setFloatingPosition(null);
        }, TRAY_DOCK_ANIMATION_MS + 40);
        return () => window.clearTimeout(timeoutId);
    }, [floatingPosition, trayDragging]);

    useEffect(() => {
        if (hidden || fullscreen || maximized) return;

        const clampSavedPosition = () => {
            if (trayDragRef.current?.active) return;
            const tray = trayRef.current;
            const current = dockPositionRef.current;
            if (!tray || !current) return;

            const rect = tray.getBoundingClientRect();
            const horizontal = current.edge === "top" || current.edge === "bottom";
            const maximum = horizontal
                ? Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - rect.width - TRAY_EDGE_GAP_PX)
                : Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - rect.height - TRAY_EDGE_GAP_PX);
            const next = {
                ...current,
                offset: clampTrayCoordinate(current.offset, TRAY_EDGE_GAP_PX, maximum),
            };
            dockPositionRef.current = next;
            setDockPosition(next);
        };

        window.addEventListener("resize", clampSavedPosition);
        clampSavedPosition();
        return () => window.removeEventListener("resize", clampSavedPosition);
    }, [hidden, fullscreen, maximized, uploadJobs.length, selectionJob]);

    function openSelection(job) {
        if (!job || !job.awaitingSelection || !Array.isArray(job.torrentFiles) || job.torrentFiles.length !== 1) return;
        promptedRef.current.add(job.jobId);
        setSelectionJob(job);
        setSelectionIndex(0);
        setError("");
        setSelection(Object.fromEntries(job.torrentFiles.map((torrent, i) => [getTorrentKey(torrent, i), (Array.isArray(torrent.files) ? torrent.files : []).map((file) => Number(file.index)),])));
    }

    function closeSelection() {
        setSelectionJob(null);
        setError("");
    }

    // Once torrent metadata has resolved, prompt for file selection automatically.
    useEffect(() => {
        if (selectionJob) return;
        const queued = uploadJobs.find((job) => job.awaitingSelection === true && job.status === "queued" && job.torrentFiles?.length === 1 && ["torrent", "http-directory", "youtube-playlist"].includes(String(job.torrentFiles[0]?.sourceType || "torrent")) && !promptedRef.current.has(job.jobId));
        if (queued) openSelection(queued);
    }, [uploadJobs, selectionJob]);

    function toggleFile(torrentKey, fileIndex) {
        setSelection((current) => {
            const next = new Set(current[torrentKey] || []);
            const index = Number(fileIndex);
            if (next.has(index)) next.delete(index); else next.add(index);
            return {...current, [torrentKey]: [...next]};
        });
    }

    async function startImport() {
        if (!selectionJob || starting) return;
        const job = selectionJob;
        let pickerClosed = false;
        setStarting(true);
        setError("");
        try {
            await runTorrentImport(job, selection, () => {
                pickerClosed = true;
                setSelectionJob(null);
                setStarting(false);
            });
        } catch (err) {
            const sourceLabel = job?.torrentFiles?.[0]?.sourceType === "http-directory" ? "directory import" : job?.torrentFiles?.[0]?.sourceType === "youtube-playlist" ? "playlist import" : "torrent download";
            const message = err instanceof Error ? err.message : `Could not start ${sourceLabel}.`;
            const token = getToken();

            if (!pickerClosed) {
                setError(message);
                // A start failure must remain retryable. Restore the queued state instead
                // of making this task terminal before the torrent child was accepted.
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: "queued",
                        message: `Could not start ${sourceLabel}: ${message}`,
                    }).catch((patchError) => console.error("Could not restore torrent task after start failure:", patchError));
                }
            } else if (err?.terminalStatus) {
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: err.terminalStatus,
                        message,
                    }).catch((patchError) => console.error("Could not save torrent task failure:", patchError));
                }
            } else {
                // A temporary progress/API failure after the child started must not mark
                // the parent terminal; the backend reconciles the batch from child state.
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: "uploading",
                        message: `Import started; waiting for server progress: ${message}`,
                    }).catch((patchError) => console.error("Could not save torrent recovery state:", patchError));
                }
            }
        } finally {
            if (!pickerClosed) setStarting(false);
        }
    }

    // Hide the portal, backdrop and picker without resetting tray or upload state.
    if (hidden || (!uploadJobs.length && !selectionJob && !fullscreen)) return null;

    const displayJobs = uploadJobs.slice().reverse().flatMap((job) => expandBrowserFileQueue(job));
    const activeCount = displayJobs.filter((job) => ["queued", "uploading", "paused"].includes(job.status)).length;
    const totalCount = displayJobs.length;
    const trayPositionStyle = !fullscreen && !trayMaximized
        ? (() => {
            const rect = trayRef.current?.getBoundingClientRect();
            const width = rect?.width || Math.min(512, Math.max(0, window.innerWidth - 32));
            const height = rect?.height || 0;
            const maxLeft = Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - width - TRAY_EDGE_GAP_PX);
            const maxTop = Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - height - TRAY_EDGE_GAP_PX);
            let position = floatingPosition;

            if (!position && dockPosition) {
                const horizontalEdge = dockPosition.edge === "top" || dockPosition.edge === "bottom";
                const offset = horizontalEdge
                    ? clampTrayCoordinate(dockPosition.offset, TRAY_EDGE_GAP_PX, maxLeft)
                    : clampTrayCoordinate(dockPosition.offset, TRAY_EDGE_GAP_PX, maxTop);
                position = {
                    left: dockPosition.edge === "left" ? TRAY_EDGE_GAP_PX
                        : dockPosition.edge === "right" ? maxLeft : offset,
                    top: dockPosition.edge === "top" ? TRAY_EDGE_GAP_PX
                        : dockPosition.edge === "bottom" ? maxTop : offset,
                };
            }

            if (!position) return undefined;
            return {
                position: "fixed",
                left: `${clampTrayCoordinate(position.left, TRAY_EDGE_GAP_PX, maxLeft)}px`,
                top: `${clampTrayCoordinate(position.top, TRAY_EDGE_GAP_PX, maxTop)}px`,
                right: "auto",
                bottom: "auto",
                transition: trayDragging
                    ? "none"
                    : "left 240ms cubic-bezier(0.2, 0.8, 0.2, 1), top 240ms cubic-bezier(0.2, 0.8, 0.2, 1)",
                willChange: trayDragging ? "left, top" : "auto",
            };
        })()
        : undefined;

    const leaveFullscreen = () => {
        if (onMinimize) {
            onMinimize();
        } else {
            navigate(returnTo, {replace: true});
        }
    };

    // Render outside the cached dashboard stacking context. The dashboard remains
    // mounted behind routes such as /clipboard, and its z-index would otherwise
    // trap this tray beneath the clipboard page sticky header.
    return createPortal((<>
        <style>{`
            .upload-tray-scrollbar { scrollbar-width: thin; scrollbar-color: #3b6955 transparent; overscroll-behavior: contain; }
            .upload-tray-scrollbar::-webkit-scrollbar { width: 5px; }
            .upload-tray-scrollbar::-webkit-scrollbar-track { background: transparent; margin-block: 8px; }
            .upload-tray-scrollbar::-webkit-scrollbar-thumb { background: #355343; border: 1px solid transparent; border-radius: 999px; background-clip: padding-box; transition: background-color 180ms ease; }
            .upload-tray-scrollbar::-webkit-scrollbar-thumb:hover { background: #3ecf8e; background-clip: padding-box; }
            @media (prefers-reduced-motion: reduce) { .upload-tray-scrollbar::-webkit-scrollbar-thumb { transition: none; } }
        `}</style>

        {trayMaximized && !fullscreen && <div data-no-pull-refresh="true" className="fixed inset-0 z-[250] bg-black/60 backdrop-blur-sm" aria-hidden="true" style={{visibility: "visible", pointerEvents: "auto"}}/>}
        <aside ref={trayRef} aria-label="Upload tray" data-no-pull-refresh="true"
               style={{visibility: "visible", pointerEvents: "auto", ...trayPositionStyle}}
               className={`min-w-0 overflow-hidden bg-[#111713] ${fullscreen
                   ? "flex h-[100dvh] w-full flex-col"
                   : trayMaximized
                       ? "fixed inset-3 z-[260] flex flex-col rounded-xl border border-[#303b34] shadow-2xl shadow-black/60"
                       : "fixed bottom-4 right-4 left-auto z-[120] w-[min(32rem,calc(100vw-2rem))] rounded-xl border border-[#303b34] shadow-2xl shadow-black/40"}`}>
            {minimized && !fullscreen ? (
                <button
                        type="button"
                        onClick={() => {
                            if (suppressMinimizedClickRef.current) {
                                suppressMinimizedClickRef.current = false;
                                return;
                            }
                            setMinimized(false);
                        }}
                        onPointerDown={handleTrayPointerDown}
                        onPointerMove={handleTrayPointerMove}
                        onPointerUp={finishTrayDrag}
                        onPointerCancel={finishTrayDrag}
                        className="flex w-full touch-none cursor-grab items-center gap-3 px-4 py-3 text-left select-none transition-colors hover:bg-[#18221b] active:cursor-grabbing"
                        aria-label="Expand upload tray">
                    <Icon name="checklist" className="text-[19px] text-[#3ecf8e]"/>
                    <span className="text-sm font-medium">Upload tray</span>
                    <span className="ml-auto text-xs text-[#9bbba7]">{activeCount} active · {totalCount} total</span>
                    <Icon name="expand_less" className="text-[18px] text-[#9bbba7]"/>
                </button>
            ) : <>
                <header
                    onPointerDown={handleTrayPointerDown}
                    onPointerMove={handleTrayPointerMove}
                    onPointerUp={finishTrayDrag}
                    onPointerCancel={finishTrayDrag}
                    className={`flex items-center justify-between gap-3 border-b border-[#29362e] bg-[#151d18] px-4 py-3 ${!fullscreen && !trayMaximized ? "cursor-grab select-none touch-none active:cursor-grabbing" : ""}`}>
                    <div className="flex min-w-0 items-center gap-2.5">
                        <Icon name="checklist" className="text-[19px] text-[#3ecf8e]"/>
                        <h2 className="text-base font-medium text-[#f3f7f4]">Upload tray</h2>
                        {activeCount > 0 &&
                            <span className="rounded-full border border-[#2b4938] bg-[#1c2c22] px-2 py-0.5 text-[12px] tabular-nums text-[#b0c8b9]">
                                {activeCount} active
                            </span>}
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                        <button type="button"
                                onClick={() => {
                                    if (fullscreen) {
                                        leaveFullscreen();
                                    } else {
                                        setMaximized((current) => !current);
                                        setMinimized(false);
                                    }
                                }}
                                className="flex h-7 w-7 items-center justify-center rounded-md text-[#9bbba7] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title={trayMaximized ? "Restore upload tray" : "Maximize upload tray"}
                                aria-label={trayMaximized ? "Restore upload tray" : "Maximize upload tray"}>
                            <Icon name={trayMaximized ? "close_fullscreen" : "open_in_full"} className="text-[17px]"/>
                        </button>
                        <button type="button"
                                onClick={() => {
                                    if (fullscreen) {
                                        leaveFullscreen();
                                    } else {
                                        setMaximized(false);
                                        setMinimized(true);
                                    }
                                }}
                                className="flex h-7 w-7 items-center justify-center rounded-md text-[#9bbba7] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title="Minimize upload tray"
                                aria-label="Minimize upload tray">
                            <Icon name={minimized ? "expand_less" : "minimize"} className="text-[17px]"/>
                        </button>
                        {typeof clearTasks === "function" && <button type="button" onClick={() => clearTasks()}
                                className="rounded-md px-2 py-1 text-[12px] text-[#b0c8b9] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title="Clear completed, failed, and cancelled uploads">
                            Clear uploads
                        </button>}
                    </div>
                </header>

                <div className={`upload-tray-scrollbar min-h-0 flex-1 space-y-1.5 overflow-y-auto p-2 ${trayMaximized ? "" : "max-h-[min(62dvh,36rem)]"}`}>
                    {!displayJobs.length && <div className="flex min-h-48 flex-col items-center justify-center px-4 py-10 text-center">
                        <Icon name="checklist" className="text-3xl text-[#3b5144]"/>
                        <p className="mt-3 text-sm text-[#c6d2ca]">No uploads yet</p>
                        <p className="mt-1 text-xs text-[#718477]">Uploads and imports will appear here with live progress.</p>
                    </div>}
                    {displayJobs.map((displayJob) => (
                        <UploadJobCard key={displayJob.displayKey || displayJob.jobId} job={displayJob} onSelectFiles={openSelection}
                                       onPause={pauseUploadJob} onResume={resumeUploadJob}
                                       onCancel={cancelUploadJob} onCancelItem={cancelQueuedUploadItem}
                                       cancelingItems={cancelingItems.get(displayJob.jobId)}
                                       onDismiss={dismissUploadJob}/>
                    ))}
                </div>
            </>}

            {selectionJob && selectionJob.torrentFiles?.[selectionIndex] && <TorrentSelectionDialog
                job={selectionJob}
                torrentIndex={selectionIndex}
                selection={selection}
                starting={starting}
                error={error}
                onToggle={toggleFile}
                onSetAll={(key, indexes) => setSelection((current) => ({...current, [key]: indexes}))}
                onClose={closeSelection}
                onNext={() => {
                    setError("");
                    setSelectionIndex((i) => i + 1);
                }}
                onStart={startImport}
            />}
        </aside>
    </>), document.body);
}