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

export {num, MAX_REASONABLE_ETA_SECONDS, nullableMetric, normalizePath, leafOf, getFileName, getTorrentKey, getItemSize, isItemDownloadComplete, isHttpUrl, isYouTubeUrl, PLACEHOLDER_NAMES, isUnresolvedName, LINK_STAGES, STAGES_WITH_PERCENT, TRAY_DOCK_STORAGE_KEY, TRAY_EDGE_GAP_PX, TRAY_DRAG_THRESHOLD_PX, TRAY_DOCK_ANIMATION_MS, clampTrayCoordinate, readSavedTrayDock, formatLinkStage, belongsToTorrent, getItemProgress, DOWNLOAD_FILL, UPLOAD_FILL, TEXT, ITEM_STATUS, ROW_SELECTOR};
