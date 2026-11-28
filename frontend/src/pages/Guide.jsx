import {Link, Navigate, useParams} from "react-router-dom";
import {ThemeToggle} from "../ThemeContext.jsx";

const chapters = [
    {slug: "getting-started", number: "01", icon: "rocket_launch", title: "Getting started", description: "Create your account, enter your workspace, and understand the first upload."},
    {slug: "workspace", number: "02", icon: "folder_open", title: "Your workspace", description: "Browse, search, organize, move, restore, and manage your files."},
    {slug: "uploads", number: "03", icon: "cloud_upload", title: "Uploads and imports", description: "Add local files or bring in content from supported links and sources."},
    {slug: "transfers", number: "04", icon: "sync_alt", title: "Transfer tray", description: "Understand queue states, progress, pause, resume, and cancellation."},
    {slug: "downloads", number: "05", icon: "download", title: "Downloads and sharing", description: "Download individual files, build ZIPs, and share files or folders."},
    {slug: "clipboard-media", number: "06", icon: "content_paste", title: "Clipboard and media", description: "Sync text and files under 10 MB, preview images, audio and PDFs, and stream supported media."},
    {slug: "access", number: "07", icon: "shield_lock", title: "Access and platform notes", description: "Learn what your account can do, what a shared link exposes, and where platforms differ."},
];

const guideContent = {
    "getting-started": {
        eyebrow: "First steps",
        title: "Get comfortable with StoreLimitless",
        intro: "StoreLimitless gives each account a file workspace. Start with the basics, then use the same workspace to upload, organize, preview, and retrieve content.",
        sections: [
            {
                title: "1. Create your account",
                text: "Use Get started to register, or Log in if you already have an account. Registration creates your account's default home directory. After signing in, the app takes you to the workspace.",
                bullets: ["Your files and folders belong to the account you signed in with.", "Use the same account on the devices where you want to access the same workspace."],
            },
            {
                title: "2. Learn the workspace layout",
                text: "The dashboard opens at your virtual home directory. Use the sidebar to move between the file workspace and Trash. Open folders to navigate deeper, use the search field to find items, and use the breadcrumbs to return to a parent folder.",
            },
            {
                title: "3. Make a first upload",
                text: "Choose Upload, select local files or a folder, and review the queue. You can also drag files or folders onto the dashboard. The transfer begins after you confirm the upload.",
                bullets: ["Storage is handled automatically; there is no destination to select.", "Folder uploads preserve the relative paths of nested folders.", "The upload dialog closes after the task has been accepted; follow its progress in the Upload tray."],
            },
            {
                title: "4. Try a remote import",
                text: "Switch the upload dialog to link mode and submit one supported source URL or one magnet URI per task. Directory and torrent imports can show a file-selection step before the selected content is transferred.",
                bullets: ["Supported source types include direct HTTP(S) files, public HTTP directory indexes, Google Drive, YouTube, magnet torrents, and additional HTTP(S) URLs.", "A remote-link task is one source at a time. Start another task for another link."],
            },
        ],
        note: "A successful import depends on the source being accessible to the server and on the relevant integration being configured. A link that opens in your own browser is not automatically downloadable by the server. Android's folder picker can enumerate up to 5,000 files in a selected folder tree.",
    },
    workspace: {
        eyebrow: "Files and folders",
        title: "Make the workspace yours",
        intro: "The dashboard is a virtual file tree, not a view of the computer running the server. Your home directory and nested folders are managed through your StoreLimitless account.",
        sections: [
            {
                title: "Browse and find items",
                text: "Open folders to navigate. Breadcrumbs show the current path, and the search field searches your file collection. The refresh icon beside the clipboard and theme controls explicitly rebuilds your account metadata cache from PostgreSQL. Reloading the website or pulling down in the Android app only reloads the existing Redis/SQLite cache.",
                bullets: ["Folder details can include recursive size information.", "The details view can show location, path, type, size, timestamps, and record ID when available."],
            },
            {
                title: "Create, rename, and move",
                text: "Create folders from the dashboard. Use an item's action menu or context menu to rename or move files and folders. Multi-selection supports bulk move operations. On touch devices, long-press and selection gestures replace desktop right-click behaviour.",
            },
            {
                title: "Select and manage multiple items",
                text: "Use the selection controls, keyboard shortcuts, context menus, or touch selection to work with several items. Drag-and-drop moves selected items within the workspace and external file drops open the upload workflow.",
            },
            {
                title: "Use Trash to recover mistakes",
                text: "Deleting an active file or folder moves it to Trash. Open Trash to restore items or permanently remove a trashed record. Permanent deletion is a destructive action and should be treated as final from the StoreLimitless file-tree point of view.",
            },
        ],
        note: "The file model separates metadata from its underlying Discord attachments. Permanently deleting a database record should not be assumed to erase provider-side attachment copies.",
    },
    uploads: {
        eyebrow: "Bring content in",
        title: "Uploads and remote imports",
        intro: "Use local upload for files already on your device, or link mode when the source is hosted elsewhere. The app uses the same destination and progress workflow for both.",
        sections: [
            {
                title: "Upload files and folders from your device",
                text: "Choose multiple files, select a folder where supported, or drag files and folders into the dashboard. Nested folder paths are recreated beneath the current folder. Browser-file selections are queued together and processed in order; chunks of the current file can transfer concurrently.",
                bullets: ["The storage destination is configured by the server and selected automatically.", "Review the selection before confirming. Dropping files on the dashboard opens the upload workflow; it does not silently upload them."],
            },
            {
                title: "Import one remote source per task",
                text: "Link mode accepts one source URL or magnet URI per task. Submit another task for each additional source. This keeps each import's progress and result distinct in the Upload tray.",
                bullets: ["Direct HTTP(S) file URLs: the URL should return file bytes, not a regular HTML page.", "HTTP directory indexes: supported standard indexes can be crawled; Bhadoo GDIndex listings are also supported: Android renders their JavaScript and pagination with native WebView, while desktop uses Playwright Chromium.", "Google Drive: file and public-folder imports are supported when the server has the required API configuration and access.", "YouTube: the server processes the media with its configured downloader and FFmpeg tools.", "Magnet torrents: on desktop, preview the file list, deselect anything you do not need, then start the selected files. The Android APK does not include the libtorrent engine, so torrent preview and downloads are unavailable there."],
            },
            {
                title: "Understand source-specific requirements",
                text: "Some import types rely on optional server-side integrations. Google Drive needs the configured Google API access. YouTube and magnet imports depend on their server-side media/torrent components.",
            },
            {
                title: "Desktop and Android differences",
                text: "Linux and Windows desktop server builds render JavaScript-driven Bhadoo directory listings using Playwright and automatically provision the matching Chromium browser on first startup. Android uses its native System WebView to execute the same listing JavaScript and load paginated rows, then feeds the rendered DOM into the shared Python parser and import pipeline. The Android APK still does not include the native libtorrent engine, so magnet-torrent preview and downloads are unavailable on Android.",
            },
        ],
        note: "Remote imports run on the server, so the server must be able to reach the source. Keep the app/browser open during local browser-file uploads because the selected files are supplied by that browser session.",
    },
    transfers: {
        eyebrow: "Track every task",
        title: "Understand the Upload tray",
        intro: "The Upload tray is the place to follow upload and import tasks after the upload dialog closes. It shows task state and, where available, item-level progress.",
        sections: [
            {
                title: "Read the states",
                text: "A task can move through states such as queued, downloading, waiting to upload, uploading, completed, failed, skipped, or cancelled. Torrent and directory imports can show individual file states as well as the parent task.",
            },
            {
                title: "Read two-stage progress",
                text: "For download-backed imports, StoreLimitless can show source download and storage upload separately. A file may be downloading from its source while already-downloaded chunks are being uploaded to storage. The two progress lanes describe different stages of the same file.",
            },
            {
                title: "Pause, resume, and cancel",
                text: "Pause and resume controls are available for browser-file upload tasks while they are uploading or paused. Use cancel for work that should not continue; cancelling a batch stops active work where possible and marks queued siblings as cancelled. A cancelled browser upload is not saved as a successful partial file.",
            },
            {
                title: "Clean up completed history",
                text: "Remove an individual terminal task with its dismiss control, or use Clear uploads to remove completed, failed, and cancelled history. Queued, uploading, and paused tasks are preserved by the clear-history action.",
            },
            {
                title: "Keep local uploads alive",
                text: "Local browser-file transfers depend on the browser's selected File objects. Keep the browser tab or Android app active until those uploads finish. Remote-link imports are handled by server workers after the server accepts the task.",
            },
        ],
        note: "The tray is synchronized through the same backend and Redis instance. Different devices only see the same task state when they are connected to the same StoreLimitless deployment and shared Redis store. A Redis task record alone cannot restart an interrupted in-memory worker after the server process stops.",
    },
    downloads: {
        eyebrow: "Get files back out",
        title: "Downloads, ZIPs, and sharing",
        intro: "Download a single file, bundle selections into a ZIP archive, or create a link so someone else can view shared content.",
        sections: [
            {
                title: "Download an individual file",
                text: "Use the file's Download action. In a browser, the browser's download manager handles the destination. In the Android app, the native downloader streams the file into the device's public Downloads folder and reports progress through an Android notification.",
            },
            {
                title: "Download folders and selections as ZIP",
                text: "Select a folder, multiple files, multiple folders, or a mixed file/folder selection and choose the ZIP download action. Give the archive a name. The server streams a virtual ZIP while reading the original file parts from storage; it does not need to stage the entire archive on disk.",
                bullets: ["A single file uses the normal file-download action.", "The ZIP selection action is available for a folder or a multi-item selection.", "Folder paths are preserved inside the archive."],
            },
            {
                title: "Share a file or folder",
                text: "Use Share on an item to create a public link. File links open the shared file view. Folder links open a read-only browser of the shared folder and its active contents. A viewer can browse and download shared content, but cannot use that link to rename, move, upload, or delete the owner's files.",
            },
            {
                title: "Treat public links carefully",
                text: "A public share link is a bearer link: anyone who has it may access the shared content. Current public share IDs are durable and do not automatically expire. Share only with people you trust and avoid posting links to private material in public places.",
            },
        ],
        note: "Private stream and download URLs are session-bound. Public share links are separate: logging out does not turn a deliberately public share into a private one.",
    },
    "clipboard-media": {
        eyebrow: "Work across devices",
        title: "Clipboard, documents, and media",
        intro: "StoreLimitless includes a saved clipboard and built-in previews so common content can be reused or opened without leaving the workspace.",
        sections: [
            {
                title: "Use the cross-device clipboard",
                text: "Open Clipboard from the dashboard. Press Ctrl+V to paste text or a file, choose Add file to open the device file picker, or choose Write text to create a text clip. Files must be strictly smaller than 10 MB (10,000,000 bytes). Save entries to your account, then sign in with the same account on another device to retrieve, download, preview, or delete them.",
                bullets: ["The clipboard accepts text and arbitrary file types strictly smaller than 10 MB.", "Images, PDFs, and audio files have built-in previews; other file types can be downloaded.", "Ctrl+V reads files exposed by the browser or WebView paste event. The Add file picker is available when the operating system does not expose a copied file to the page.", "The saved clipboard is account-synchronized; it is not an automatic mirror of every device's operating-system clipboard."],
            },
            {
                title: "Preview supported files",
                text: "StoreLimitless can preview PDFs, audio, Markdown, common text/source formats, and supported video files. The video player includes seeking, volume, playback speed, and fullscreen controls. Captions can be toggled when the media provides supported text tracks.",
            },
            {
                title: "Know the video compatibility boundary",
                text: "Video is streamed from the stored file parts using HTTP byte ranges. StoreLimitless does not transcode or extract tracks to make an unsupported file playable. Playback therefore depends on the browser or Android device supporting the video's container and codecs. On Android, use Open with another player when the device's WebView cannot decode a file.",
            },
            {
                title: "Use a media player outside the app",
                text: "For a video, Copy stream URL creates a shareable stream URL intended for a player such as VLC. Treat that URL as sensitive because it grants access to the stream it references.",
            },
        ],
        note: "Preview support depends on the file format and the browser/device. A file can be stored and downloaded successfully even when its codec cannot be previewed by that device.",
    },
    access: {
        eyebrow: "Account and platform boundaries",
        title: "What your account can access",
        intro: "StoreLimitless separates account-managed actions from read-only public sharing. These boundaries explain what you can do after signing in and what a recipient can do with a link.",
        sections: [
            {
                title: "Your account and your workspace",
                text: "After login, file-management routes operate on the authenticated account's own records. You can browse, upload, rename, move, share, download, and manage items in your workspace. The backend checks ownership for protected operations; knowing another item's ID is not permission to manage it.",
            },
            {
                title: "What a public recipient can do",
                text: "A public file link gives access to that shared file. A public folder link exposes a read-only view of the shared folder tree and its active contents. Public recipients can inspect and download what is shared, but they do not receive the owner's account session or file-management controls.",
            },
            {
                title: "Where file contents are stored",
                text: "Discord stores file parts as attachments behind the scenes. PostgreSQL stores the logical file/folder metadata and the ordered references used to reconstruct files. The local transfer cache is temporary; it is not the canonical copy of your stored content.",
            },
            {
                title: "Storage limits and availability",
                text: "StoreLimitless does not promise unlimited capacity. Practical file size, availability, and retention depend on Discord's rules, the server operator's configuration, and the health of the metadata database and storage channel. A 10 MiB provider part size is a chunking setting, not a maximum whole-file size.",
            },
            {
                title: "FTP access",
                text: "The desktop FTP interface exposes the same account-owned virtual home directory and file records. The standalone Android APK does not bundle the desktop FTP server. FTP is a separate client workflow on the desktop/server host (port 2121 by default). Use only a trusted network or a protected tunnel: the built-in server uses plain FTP. New-file uploads and resumable downloads are supported; overwriting, appending and resuming uploads are not supported.",
            },
            {
                title: "Platform differences",
                text: "The browser and desktop builds provide the desktop-oriented workflows. The standalone Android app runs its own local API inside the app and displays the workspace in a native WebView; it adds native Downloads saving and notifications. Android does not bundle the desktop FTP server, Playwright, or libtorrent engine. Force-stopping the app or killing its process can interrupt an in-flight browser-file upload. Video preview remains dependent on the device's codecs and WebView implementation.",
            },
        ],
        note: "Use HTTPS for public deployments. Treat public share links, copied stream URLs, account credentials, and exported backups as sensitive information.",
    },
};

function Brand() {
    return <Link to="/" className="inline-flex items-center gap-2.5 rounded-md text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#3ecf8e]" aria-label="StoreLimitless home">
        <span className="flex h-9 w-9 items-center justify-center rounded-xl border border-[#3ecf8e]/30 bg-[#3ecf8e]/10 text-[#3ecf8e] shadow-[0_0_30px_rgba(62,207,142,0.08)]">
            <span className="material-symbols-outlined text-[22px]" aria-hidden="true">cloud</span>
        </span>
        <span className="text-[15px] font-semibold tracking-tight">Store<span className="text-[#3ecf8e]">Limitless</span></span>
    </Link>;
}

function GuideHeader() {
    return <header className="fixed inset-x-0 top-0 z-50 border-b border-white/[0.07] bg-[#0b0e0c]/85 backdrop-blur-xl">
        <div className="mx-auto flex h-[72px] max-w-7xl items-center justify-between px-5 sm:px-8 lg:px-10">
            <Brand/>
            <nav className="hidden items-center gap-7 md:flex" aria-label="Main navigation">
                <Link to="/" className="rounded-sm text-sm text-[#a6b0aa] transition-colors hover:text-white">Home</Link>
                <a href="/#features" className="rounded-sm text-sm text-[#a6b0aa] transition-colors hover:text-white">Features</a>
                <a href="/#how-it-works" className="rounded-sm text-sm text-[#a6b0aa] transition-colors hover:text-white">How it works</a>
                <Link to="/guide" className="rounded-sm text-sm font-medium text-[#3ecf8e]">User guide</Link>
                <a href="https://github.com/Dream2503/Store-Limitless" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 rounded-sm text-sm text-[#a6b0aa] transition-colors hover:text-white">
                    <span className="material-symbols-outlined text-[17px]" aria-hidden="true">code</span>GitHub
                </a>
            </nav>
            <div className="hidden items-center gap-3 md:flex">
                <Link to="/login" className="rounded-lg px-4 py-2.5 text-sm font-medium text-[#c3ccc6] transition-colors hover:bg-white/[0.05] hover:text-white">Log in</Link>
                <Link to="/signup" className="inline-flex items-center gap-2 rounded-lg bg-[#3ecf8e] px-4 py-2.5 text-sm font-semibold text-[#07130d] transition hover:bg-[#63dba6]">Get started <span className="material-symbols-outlined text-[17px]" aria-hidden="true">arrow_outward</span></Link>
                <ThemeToggle/>
            </div>
            <div className="flex items-center gap-2 md:hidden"><ThemeToggle/><Link to="/signup" className="rounded-lg bg-[#3ecf8e] px-3 py-2 text-xs font-semibold text-[#07130d]">Get started</Link></div>
        </div>
    </header>;
}

function ChapterNavigation({current}) {
    return <aside className="lg:sticky lg:top-24 lg:self-start">
        <div className="rounded-2xl border border-[#26332b] bg-[#101512] p-3 shadow-[0_12px_36px_rgba(0,0,0,0.12)]">
            <p className="px-3 pb-2 pt-2 text-[10px] font-semibold uppercase tracking-[0.18em] text-[#718078]">Guide chapters</p>
            <nav className="grid gap-1 sm:grid-cols-2 lg:grid-cols-1" aria-label="Guide chapters">
                <Link to="/guide" className={`flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-colors ${!current ? "bg-[#3ecf8e]/10 text-[#82e4b4]" : "text-[#a6b0aa] hover:bg-white/[0.04] hover:text-white"}`}>
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">menu_book</span>Guide overview
                </Link>
                {chapters.map((chapter) => <Link key={chapter.slug} to={`/guide/${chapter.slug}`}
                    className={`flex min-w-0 items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-colors ${current === chapter.slug ? "bg-[#3ecf8e]/10 text-[#82e4b4]" : "text-[#a6b0aa] hover:bg-white/[0.04] hover:text-white"}`}>
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">{chapter.icon}</span>
                    <span className="min-w-0 flex-1">{chapter.title}</span>
                    <span className="font-mono text-[10px] text-[#607268]">{chapter.number}</span>
                </Link>)}
            </nav>
            <div className="mt-3 border-t border-white/[0.07] px-3 pt-4">
                <p className="text-xs font-medium text-[#c4cec7]">Ready to try it?</p>
                <p className="mt-1 text-[11px] leading-5 text-[#849088]">Create an account and open your workspace.</p>
                <Link to="/signup" className="mt-3 inline-flex items-center gap-1.5 text-xs font-semibold text-[#3ecf8e] hover:text-[#83e7b7]">Create account <span className="material-symbols-outlined text-[15px]" aria-hidden="true">arrow_forward</span></Link>
            </div>
        </div>
    </aside>;
}

function Overview() {
    return <>
        <div className="max-w-3xl">
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-[#3ecf8e]">Start here</p>
            <h2 className="mt-3 text-2xl font-semibold tracking-[-0.04em] text-white sm:text-3xl">Explore the workspace, one workflow at a time.</h2>
            <p className="mt-4 text-sm leading-7 text-[#96a29a]">This guide explains what each part of StoreLimitless does, how to use it, and where the boundaries are. Choose a chapter to see the steps and practical notes.</p>
        </div>
        <div className="mt-8 grid gap-3 sm:grid-cols-2">
            {chapters.map((chapter) => <Link key={chapter.slug} to={`/guide/${chapter.slug}`}
                className="group rounded-2xl border border-[#26332b] bg-[#101512] p-5 transition duration-200 hover:-translate-y-0.5 hover:border-[#3ecf8e]/30 hover:bg-[#131a16]">
                <div className="flex items-center justify-between gap-3">
                    <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-[#3ecf8e]/15 bg-[#3ecf8e]/[0.08] text-[#58d99f]"><span className="material-symbols-outlined text-[21px]" aria-hidden="true">{chapter.icon}</span></span>
                    <span className="font-mono text-[11px] text-[#607268]">{chapter.number}</span>
                </div>
                <h3 className="mt-4 text-sm font-semibold text-[#edf3ef]">{chapter.title}</h3>
                <p className="mt-2 text-xs leading-6 text-[#8f9b93]">{chapter.description}</p>
                <span className="mt-4 inline-flex items-center gap-1 text-xs font-semibold text-[#3ecf8e]">Read chapter <span className="material-symbols-outlined text-[15px] transition-transform group-hover:translate-x-1" aria-hidden="true">arrow_forward</span></span>
            </Link>)}
        </div>
        <section className="mt-8 rounded-2xl border border-[#3ecf8e]/15 bg-[#3ecf8e]/[0.045] p-5 sm:p-6">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-[#3ecf8e]">The short version</p>
            <div className="mt-4 grid gap-5 sm:grid-cols-3">
                <div><span className="material-symbols-outlined text-[21px] text-[#73dca9]" aria-hidden="true">account_tree</span><h3 className="mt-2 text-sm font-semibold text-white">One account workspace</h3><p className="mt-1 text-xs leading-5 text-[#8f9b93]">Your files and folders live in your account's virtual home tree.</p></div>
                <div><span className="material-symbols-outlined text-[21px] text-[#73dca9]" aria-hidden="true">database</span><h3 className="mt-2 text-sm font-semibold text-white">Configured storage</h3><p className="mt-1 text-xs leading-5 text-[#8f9b93]">Discord stores file parts behind the scenes; PostgreSQL tracks the file tree and references.</p></div>
                <div><span className="material-symbols-outlined text-[21px] text-[#73dca9]" aria-hidden="true">share</span><h3 className="mt-2 text-sm font-semibold text-white">Controlled sharing</h3><p className="mt-1 text-xs leading-5 text-[#8f9b93]">Your account manages its own files. Public links expose only the item or folder you chose to share.</p></div>
            </div>
        </section>
    </>;
}

function GuideArticle({slug, article}) {
    const index = chapters.findIndex((chapter) => chapter.slug === slug);
    const previous = index > 0 ? chapters[index - 1] : null;
    const next = index >= 0 && index < chapters.length - 1 ? chapters[index + 1] : null;
    return <>
        <div className="border-b border-white/[0.07] pb-7">
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-[#3ecf8e]">{article.eyebrow}</p>
            <h2 className="mt-3 text-2xl font-semibold tracking-[-0.04em] text-white sm:text-3xl">{article.title}</h2>
            <p className="mt-4 max-w-3xl text-sm leading-7 text-[#96a29a]">{article.intro}</p>
        </div>
        <div className="divide-y divide-white/[0.07]">
            {article.sections.map((section, sectionIndex) => <section key={section.title} className="py-7 first:pt-7">
                <div className="flex items-start gap-3">
                    <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-[#3ecf8e]/15 bg-[#3ecf8e]/[0.07] font-mono text-[10px] text-[#67d9a3]">{String(sectionIndex + 1).padStart(2, "0")}</span>
                    <div className="min-w-0 flex-1">
                        <h3 className="text-base font-semibold text-[#eaf0ec]">{section.title}</h3>
                        <p className="mt-2 text-sm leading-7 text-[#98a59d]">{section.text}</p>
                        {section.bullets && <ul className="mt-3 space-y-2.5">
                            {section.bullets.map((bullet) => <li key={bullet} className="flex gap-2.5 text-sm leading-6 text-[#aab5ae]">
                                <span className="mt-[9px] h-1.5 w-1.5 shrink-0 rounded-full bg-[#3ecf8e]" aria-hidden="true"/><span>{bullet}</span>
                            </li>)}
                        </ul>}
                    </div>
                </div>
            </section>)}
        </div>
        {article.note && <aside className="mt-2 rounded-xl border border-[#d5a95f]/20 bg-[#d5a95f]/[0.055] p-4 sm:p-5">
            <div className="flex items-start gap-3"><span className="material-symbols-outlined text-[20px] text-[#d5b476]" aria-hidden="true">info</span><div><p className="text-xs font-semibold text-[#e7c98d]">Good to know</p><p className="mt-1.5 text-xs leading-6 text-[#b7aa8c]">{article.note}</p></div></div>
        </aside>}
        <div className="mt-8 grid gap-3 sm:grid-cols-2">
            {previous ? <Link to={`/guide/${previous.slug}`} className="rounded-xl border border-[#26332b] bg-[#101512] p-4 transition hover:border-[#3ecf8e]/25"><p className="text-[10px] uppercase tracking-[0.16em] text-[#6d7d73]">Previous chapter</p><p className="mt-2 text-sm font-semibold text-[#dce8e0]">← {previous.title}</p></Link> : <Link to="/guide" className="rounded-xl border border-[#26332b] bg-[#101512] p-4 transition hover:border-[#3ecf8e]/25"><p className="text-[10px] uppercase tracking-[0.16em] text-[#6d7d73]">Guide overview</p><p className="mt-2 text-sm font-semibold text-[#dce8e0]">← All chapters</p></Link>}
            {next && <Link to={`/guide/${next.slug}`} className="rounded-xl border border-[#26332b] bg-[#101512] p-4 text-right transition hover:border-[#3ecf8e]/25"><p className="text-[10px] uppercase tracking-[0.16em] text-[#6d7d73]">Next chapter</p><p className="mt-2 text-sm font-semibold text-[#dce8e0]">{next.title} →</p></Link>}
        </div>
    </>;
}

export default function Guide() {
    const {topic} = useParams();
    const article = topic ? guideContent[topic] : null;
    if (topic && !article) return <Navigate to="/guide" replace/>;

    return <div className="min-h-screen overflow-x-hidden bg-[#0b0e0c] text-[#f3f7f4] selection:bg-[#3ecf8e]/30 selection:text-white"
        style={{fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"}}>
        <GuideHeader/>
        <main className="px-5 pb-20 pt-[108px] sm:px-8 lg:px-10">
            <div className="mx-auto max-w-7xl">
                <div className="mb-9 max-w-3xl">
                    <div className="inline-flex items-center gap-2 rounded-full border border-[#3ecf8e]/20 bg-[#3ecf8e]/[0.07] px-3 py-1.5 text-xs font-medium text-[#95e6bd]">
                        <span className="h-1.5 w-1.5 rounded-full bg-[#3ecf8e] shadow-[0_0_12px_rgba(62,207,142,0.8)]"/>StoreLimitless user manual
                    </div>
                    <h1 className="mt-5 text-3xl font-semibold leading-tight tracking-[-0.05em] text-white sm:text-5xl">StoreLimitless user guide</h1>
                    <p className="mt-4 max-w-2xl text-sm leading-7 text-[#9aa79f] sm:text-base">A practical manual for the workspace, transfers, sharing, clipboard, previews, and account boundaries. Choose a chapter below to see how each workflow works.</p>
                    <div className="mt-5 flex flex-wrap items-center gap-3 text-xs text-[#7f8d84]">
                        <Link to="/" className="inline-flex items-center gap-1.5 hover:text-white"><span className="material-symbols-outlined text-[15px]" aria-hidden="true">arrow_back</span>Back to home</Link>
                        <span className="text-[#405047]">/</span><span className="text-[#3ecf8e]">{article ? chapters.find((chapter) => chapter.slug === topic)?.title : "Guide overview"}</span>
                    </div>
                </div>
                <div className="grid items-start gap-6 lg:grid-cols-[260px_minmax(0,1fr)] lg:gap-8">
                    <ChapterNavigation current={topic}/>
                    <article className="min-w-0 rounded-2xl border border-[#26332b] bg-[#0f1411] p-5 shadow-[0_20px_60px_rgba(0,0,0,0.16)] sm:p-7 lg:p-9">
                        {article ? <GuideArticle slug={topic} article={article}/> : <Overview/>}
                    </article>
                </div>
                <div className="mt-8 flex flex-col gap-4 rounded-2xl border border-[#3ecf8e]/20 bg-[#101813] px-5 py-7 sm:flex-row sm:items-center sm:justify-between sm:px-7">
                    <div><p className="text-base font-semibold text-white">Ready to explore the workspace?</p><p className="mt-1 text-sm text-[#91a097]">Create an account or return to your existing one.</p></div>
                    <div className="flex flex-wrap gap-2"><Link to="/signup" className="inline-flex min-h-10 items-center justify-center rounded-lg bg-[#3ecf8e] px-4 py-2 text-xs font-semibold text-[#07130d] hover:bg-[#66dca8]">Get started</Link><Link to="/login" className="inline-flex min-h-10 items-center justify-center rounded-lg border border-white/10 px-4 py-2 text-xs font-medium text-white hover:bg-white/[0.05]">Log in</Link></div>
                </div>
            </div>
        </main>
        <footer className="border-t border-white/[0.08] bg-[#090c0a] px-5 py-7 sm:px-8 lg:px-10">
            <div className="mx-auto flex max-w-7xl flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <div><Brand/><p className="mt-2 text-xs text-[#768279]">A clear guide to the StoreLimitless workspace.</p></div>
                <div className="flex flex-wrap items-center gap-5 text-xs text-[#98a39b]"><Link to="/" className="hover:text-white">Home</Link><Link to="/guide" className="hover:text-white">Guide overview</Link><Link to="/login" className="hover:text-white">Log in</Link><a href="https://github.com/Dream2503/Store-Limitless" target="_blank" rel="noopener noreferrer" className="hover:text-[#3ecf8e]">GitHub ↗</a></div>
            </div>
            <p className="mx-auto mt-6 max-w-7xl border-t border-white/[0.06] pt-4 text-[11px] text-[#77837a]">© {new Date().getFullYear()} StoreLimitless. All rights reserved.</p>
        </footer>
    </div>;
}
