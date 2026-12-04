import {useRef} from "react";
import {iconBtn} from "../constants.js";
import {formatDate, formatFileSize, getFileIcon} from "../utils.js";
import DashboardHeaderActions from "./DashboardHeaderActions.jsx";

/**
 * Main dashboard workspace: search, breadcrumbs, folder cards, and file rows.
 * State and interaction handlers remain owned by DashboardPage.
 */
export default function DashboardWorkspace(props) {
    const sortPointerRef = useRef(false);
    const {
        active,
        setSidebarOpen,
        searchQuery,
        setSearchQuery,
        isTrash,
        selectionSurfaceRef,
        handleSelectionMouseDown,
        handleTouchBackgroundStart,
        handleTouchItemStart,
        handleBackgroundContextMenu,
        suppressClickRef,
        clearSelection,
        breadcrumbSegments,
        openFolder,
        dropTargetKey,
        pageError,
        fetchFiles,
        onForceRefresh,
        searchError,
        isSearching,
        loadingFiles,
        isSearchBusy,
        filteredFolders,
        filteredFiles,
        fileSort,
        onSortFiles,
        isEmpty,
        marquee,
        selectedItems,
        handleSelectItem,
        beginMoveDrag,
        handleItemContextMenu,
        openSelectedItem,
        handleItemMenuButton,
        draggingKeys,
    } = props;

    return (<div className="flex h-screen w-full min-w-0 flex-1 flex-col md:ml-60">
        {/* Header */}
        <header
            className="fixed top-0 right-0 z-40 flex h-14 w-full items-center justify-between border-b border-[#2e2e2e] bg-[#171717] px-6 md:w-[calc(100%-240px)]">
            <div className="flex min-w-0 flex-1 items-center gap-4">
                <button
                    type="button"
                    className="text-[#898989] transition-colors hover:text-[#fafafa] md:hidden"
                    onClick={() => setSidebarOpen(true)}
                    aria-label="Open menu"
                >
                    <span className="material-symbols-outlined" aria-hidden="true">
                        menu
                    </span>
                </button>

                <div className="relative hidden w-full max-w-[360px] shrink-0 sm:block">
                    <span
                        className="material-symbols-outlined absolute left-3 top-1/2 -translate-y-1/2 text-[#707070]"
                        style={{fontSize: 18}}
                        aria-hidden="true"
                    >
                        search
                    </span>
                    <input
                        type="text"
                        value={searchQuery}
                        onChange={(event) => setSearchQuery(event.target.value)}
                        placeholder={isTrash ? "Search trash…" : "Search files and folders…"}
                        aria-label={isTrash ? "Search trash" : "Search files and folders"}
                        data-file-search-input="true"
                        className="h-8 w-full rounded-md border border-[#363636] bg-white/[0.026] pl-9 pr-3 text-sm text-[#fafafa] outline-none transition-colors placeholder:text-[#707070] focus:border-[#707070] focus:ring-2 focus:ring-[#4d4d4d]/50"
                    />
                </div>
            </div>
            <DashboardHeaderActions active={active} loadingFiles={loadingFiles} onForceRefresh={onForceRefresh}/>
        </header>

        {/* Main View Area */}
        <main className="dashboard-main-scroll min-h-0 min-w-0 w-full flex-1 overflow-y-auto bg-[#1c1c1c] px-4 pb-8 pt-20 md:px-8">
            <div
                ref={selectionSurfaceRef}
                onMouseDown={handleSelectionMouseDown}
                onTouchStart={handleTouchBackgroundStart}
                onContextMenu={handleBackgroundContextMenu}
                onClick={(event) => {
                    // Clicking empty space clears the selection, like the desktop.
                    // Do not clear after a marquee drag or when interacting with an item/control.
                    if (suppressClickRef.current) return;
                    if (event.target.closest("[data-selection-id], [data-selection-ignore], button, input, textarea, select, a")) return;
                    clearSelection();
                }}
                className="dashboard-selection-surface relative min-h-full w-full min-w-0 select-none"
            >
                {!isTrash ? (<div
                    className="dashboard-location-banner mb-6 w-full rounded-xl border border-[#343434] bg-gradient-to-r from-[#202020] via-[#1d1d1d] to-[#191919] px-4 py-3.5 shadow-[0_8px_28px_rgba(0,0,0,0.12)] sm:px-5">
                    <div className="flex min-w-0 items-center gap-3">
                        <div
                            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#3ecf8e]/20 bg-[#3ecf8e]/10 text-[#3ecf8e]">
                            <span className="material-symbols-outlined text-[21px]" aria-hidden="true">folder_open</span>
                        </div>
                        <div className="min-w-0 flex-1">
                            <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#707070]">Current location</p>
                            <nav aria-label="Folder path" className="mt-1 flex w-full min-w-0 max-w-full flex-wrap items-center gap-x-1.5 gap-y-1 text-sm">
                                {breadcrumbSegments.map(({label, path, isHome}, i) => (
                                    <span key={`${path}-${i}`} className="inline-flex min-w-0 max-w-full items-center gap-1.5">
                                    {i > 0 && <span className="material-symbols-outlined text-[16px] text-[#555555]"
                                                    aria-hidden="true">chevron_right</span>}
                                        <button
                                            type="button"
                                            onClick={(event) => {
                                                if (suppressClickRef.current) {
                                                    event.preventDefault();
                                                    return;
                                                }
                                                openFolder(isHome ? "" : path);
                                            }}
                                            data-drop-path={isHome ? "/home" : path}
                                            data-drop-key={`breadcrumb-drop:${isHome ? "/home" : path}`}
                                            aria-current={i === breadcrumbSegments.length - 1 ? "location" : undefined}
                                            className={`max-w-full truncate rounded px-1 py-0.5 transition-colors hover:bg-white/[0.06] hover:text-[#fafafa] ${dropTargetKey === `breadcrumb-drop:${isHome ? "/home" : path}` ? "bg-[#3ecf8e]/15 text-[#3ecf8e] ring-1 ring-[#3ecf8e]/40" : i === breadcrumbSegments.length - 1 ? "font-medium text-[#fafafa]" : "text-[#929292]"}`}
                                            title={label}
                                        >
                                        {label}
                                    </button>
                                </span>))}
                            </nav>
                        </div>
                    </div>
                </div>) : (<div className="mb-6 flex w-full items-center gap-3 rounded-xl border border-[#343434] bg-[#202020] px-4 py-3.5 sm:px-5">
                    <div
                        className="flex h-10 w-10 items-center justify-center rounded-lg border border-[#f5a524]/20 bg-[#f5a524]/10 text-[#f5a524]">
                        <span className="material-symbols-outlined text-[21px]" aria-hidden="true">delete</span>
                    </div>
                    <div>
                        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#707070]">File management</p>
                        <h2 className="mt-1 text-sm font-medium text-[#fafafa]">Trash</h2>
                    </div>
                </div>)}

                {pageError && (<div
                    className="mb-6 flex items-center justify-between rounded-md border border-[#e5484d]/30 bg-[#e5484d]/10 px-4 py-3 text-sm text-[#ff6369]">
                    <span>{pageError}</span>
                    <button type="button" onClick={fetchFiles} className="text-xs underline underline-offset-4">
                        Retry
                    </button>
                </div>)}

                {searchError && isSearching && (
                    <div className="mb-6 rounded-md border border-[#e5484d]/30 bg-[#e5484d]/10 px-4 py-3 text-sm text-[#ff6369]">
                        {searchError}
                    </div>)}

                {(loadingFiles || isSearchBusy) ? (<div className="flex flex-col items-center justify-center py-24 text-sm text-[#898989]">
                    <span className="material-symbols-outlined mb-3 animate-spin text-[32px]" aria-hidden="true">
                        progress_activity
                    </span>
                    {isSearchBusy ? "Searching cached files…" : "Loading your files and folders…"}
                </div>) : (<>
                    {isSearching && !searchError && (<p className="mb-4 text-xs text-[#707070]">
                        Search results across all folders
                    </p>)}
                    {filteredFolders.length > 0 && (<div className="mb-8">
                        <h3 className="mb-3 flex items-center gap-2 text-sm font-medium text-[#b4b4b4]">
                                <span className="material-symbols-outlined text-[18px] text-[#898989]" aria-hidden="true">
                                    folder
                                </span>
                            Folders
                        </h3>

                        <div className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
                            {filteredFolders.map(({path, id, is_deleted: folderIsDeleted, total_size_bytes: totalSizeBytes}) => {
                                const displayName = path.split("/").pop();
                                const itemKey = `folder:${id}`;
                                const isSelected = selectedItems.has(itemKey);
                                const selectionItem = {
                                    key: itemKey,
                                    type: "folder",
                                    id,
                                    name: displayName,
                                    path,
                                    is_deleted: Boolean(folderIsDeleted),
                                    object: {path, id, is_deleted: Boolean(folderIsDeleted), total_size_bytes: totalSizeBytes ?? 0}
                                };
                                const folderDropKey = `folder-drop:${id}`;
                                const isFolderDropTarget = dropTargetKey === folderDropKey;
                                return (<div
                                    key={path}
                                    data-selection-id={itemKey}
                                    onMouseDown={(event) => beginMoveDrag(event, selectionItem)}
                                    onTouchStart={(event) => handleTouchItemStart(event, selectionItem)}
                                    onDragStart={(event) => event.preventDefault()}
                                    data-drop-path={path}
                                    data-drop-key={folderDropKey}
                                    onClick={(event) => handleSelectItem(selectionItem, event)}
                                    onContextMenu={(event) => handleItemContextMenu(event, selectionItem)}
                                    onDoubleClick={(event) => {
                                        if (isTrash || suppressClickRef.current) return;
                                        event.preventDefault();
                                        openFolder(path);
                                    }}
                                    className={`group relative min-w-0 select-none cursor-default rounded-lg border p-4 text-left transition-all duration-200 ease-out motion-reduce:transition-none ${isFolderDropTarget ? "border-[#3ecf8e] bg-[#3ecf8e]/[0.14] ring-2 ring-[#3ecf8e]/30" : isSelected ? "border-[#3ecf8e]/60 bg-[#3ecf8e]/[0.08] ring-1 ring-[#3ecf8e]/30" : "border-[#2e2e2e] bg-[#1f1f1f] hover:border-[#4d4d4d] hover:bg-[#232323]"}`}
                                    style={draggingKeys.has(itemKey) ? {
                                        opacity: 0, transform: "scale(0.985)", pointerEvents: "none",
                                    } : undefined}
                                >
                                    <button
                                        type="button"
                                        draggable={false}
                                        className={`block w-full min-w-0 select-none text-left ${isTrash ? "cursor-default" : "cursor-pointer"}`}
                                    >
                                                <span
                                                    className="material-symbols-outlined text-[36px] text-[#898989] transition-colors group-hover:text-[#3ecf8e]"
                                                    style={{fontVariationSettings: "'FILL' 1"}}
                                                    aria-hidden="true"
                                                >
                                                    folder
                                                </span>
                                        <p className="mt-3 truncate text-sm text-[#fafafa]">
                                            {displayName}
                                        </p>
                                    </button>
                                    <div
                                        data-selection-ignore
                                        onClick={(event) => event.stopPropagation()}
                                        onDoubleClick={(event) => event.stopPropagation()}
                                        className="absolute right-2 top-2 flex items-center gap-0.5 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100">
                                        <button
                                            type="button"
                                            onClick={(event) => handleItemMenuButton(event, selectionItem)}
                                            onContextMenu={(event) => {
                                                event.preventDefault();
                                                event.stopPropagation();
                                            }}
                                            title={isTrash ? "Folder options" : "Folder options"}
                                            aria-label={`Options for folder ${displayName}`}
                                            className={iconBtn}
                                        >
                                            <span className="material-symbols-outlined text-[18px]">more_vert</span>
                                        </button>
                                    </div>
                                </div>);
                            })}
                        </div>
                    </div>)}

                    {isEmpty ? (<div className="flex flex-col items-center justify-center py-24 text-[#898989]">
                            <span className="material-symbols-outlined mb-4 text-[48px] text-[#4d4d4d]" aria-hidden="true">
                                {isTrash ? "auto_delete" : "cloud_off"}
                            </span>
                        <p className="text-sm font-medium text-[#fafafa]">
                            {isTrash ? "Trash is empty" : searchQuery ? "No matching files or folders" : "No files yet"}
                        </p>
                    </div>) : (filteredFiles.length > 0 && (<div>
                        <div className="mb-3 flex min-w-0 flex-wrap items-center justify-between gap-2">
                            <h3 className="flex items-center gap-2 text-sm font-medium text-[#b4b4b4]">
                                <span className="material-symbols-outlined text-[18px] text-[#898989]" aria-hidden="true">description</span>
                                Files
                            </h3>
                            <label data-selection-ignore onPointerDown={() => { sortPointerRef.current = true; }} className="flex min-w-0 max-w-full items-center gap-1.5 rounded-lg border border-[#343434] bg-[#202020] px-2 text-[#a8b5ad] sm:hidden">
                                <span className="material-symbols-outlined shrink-0 text-[18px]" aria-hidden="true">sort</span>
                                <span className="shrink-0 text-xs">Sort:</span>
                                <select aria-label="Sort files" value={`${fileSort?.key || "name"}:${fileSort?.direction || "asc"}`}
                                    onKeyDown={() => { sortPointerRef.current = false; }}
                                    onBlur={() => { sortPointerRef.current = false; }}
                                    onChange={(event) => {
                                        const select = event.currentTarget;
                                        const [key, direction] = select.value.split(":");
                                        onSortFiles?.(key, direction);
                                        // Native mobile pickers can leave the select focused after closing.
                                        // Release pointer focus without interrupting keyboard navigation.
                                        if (sortPointerRef.current) select.blur();
                                    }}
                                    className="min-h-10 min-w-0 max-w-full cursor-pointer rounded bg-[#202020] py-2 pr-1 text-xs text-[#fafafa] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#3ecf8e]">
                                    <option value="id:asc">ID (lowest first)</option>
                                    <option value="id:desc">ID (highest first)</option>
                                    <option value="name:asc">Name (A–Z)</option>
                                    <option value="name:desc">Name (Z–A)</option>
                                    <option value="size:asc">Size (smallest first)</option>
                                    <option value="size:desc">Size (largest first)</option>
                                    <option value="modified:asc">Date modified (oldest first)</option>
                                    <option value="modified:desc">Date modified (newest first)</option>
                                    <option value="description:asc">Description (A–Z)</option>
                                    <option value="description:desc">Description (Z–A)</option>
                                    <option value="total_parts:asc">Total parts (fewest first)</option>
                                    <option value="total_parts:desc">Total parts (most first)</option>
                                </select>
                            </label>
                        </div>

                        <div
                            className="min-w-0 overflow-x-auto rounded-lg border border-[#2e2e2e] bg-[#1c1c1c]"
                            onWheel={(event) => {
                                const table = event.currentTarget;
                                const main = table.closest(".dashboard-main-scroll");
                                const horizontalDelta = event.shiftKey ? event.deltaY : event.deltaX;
                                const canScrollHorizontally = horizontalDelta !== 0
                                    && table.scrollWidth > table.clientWidth
                                    && (horizontalDelta < 0
                                        ? table.scrollLeft > 0
                                        : table.scrollLeft + table.clientWidth < table.scrollWidth - 1);
                                const canScrollVertically = !event.shiftKey
                                    && event.deltaY !== 0
                                    && main
                                    && (event.deltaY < 0
                                        ? main.scrollTop > 0
                                        : main.scrollTop + main.clientHeight < main.scrollHeight - 1);

                                if (canScrollHorizontally || canScrollVertically) {
                                    event.preventDefault();
                                    if (canScrollHorizontally) table.scrollLeft += horizontalDelta;
                                    if (canScrollVertically) main.scrollTop += event.deltaY;
                                }
                            }}
                        >
                            <div className="min-w-0 sm:min-w-[1100px]">
                                <div className="hidden sm:grid sm:grid-cols-[64px_minmax(280px,3fr)_135px_110px_150px_100px_36px] items-center gap-3 border-b border-[#2e2e2e] bg-[#1f1f1f] px-4 py-2.5">
                                    {[
                                        ["id", "ID"],
                                        ["name", "Name"],
                                        ["description", "Description"],
                                        ["size", "Size"],
                                    ].map(([key, label]) => {
                                        const direction = fileSort?.key === key
                                            ? fileSort.direction
                                            : !fileSort && key === "name" ? "asc" : null;
                                        return <div key={key} role="columnheader"
                                            aria-sort={direction === "asc" ? "ascending" : direction === "desc" ? "descending" : "none"}>
                                            <button type="button" onClick={() => onSortFiles?.(key)}
                                                className="group inline-flex items-center gap-1 rounded-sm text-left text-xs font-medium text-[#a8b5ad] transition-colors hover:text-[#3ecf8e] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#3ecf8e]"
                                                aria-label={direction ? `Sort by ${label}, currently ${direction === "asc" ? "ascending" : "descending"}` : `Sort by ${label}`}>
                                                {label}
                                                <span className={`material-symbols-outlined text-[14px] ${direction ? "opacity-100 text-[#3ecf8e]" : "opacity-0 group-hover:opacity-60"}`}>
                                                    {direction === "asc" ? "arrow_upward" : direction === "desc" ? "arrow_downward" : "unfold_more"}
                                                </span>
                                            </button>
                                        </div>;
                                    })}
                                    <div role="columnheader"
                                        aria-sort={fileSort?.key === "modified" ? (fileSort.direction === "asc" ? "ascending" : "descending") : "none"}>
                                        <button type="button" onClick={() => onSortFiles?.("modified")}
                                            className="group inline-flex items-center gap-1 rounded-sm text-left text-xs font-medium text-[#a8b5ad] transition-colors hover:text-[#3ecf8e] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#3ecf8e]"
                                            aria-label={fileSort?.key === "modified" ? `Sort by Date Modified, currently ${fileSort.direction === "asc" ? "ascending" : "descending"}` : "Sort by Date Modified"}>
                                            Date Modified
                                            <span className={`material-symbols-outlined text-[14px] ${fileSort?.key === "modified" ? "opacity-100 text-[#3ecf8e]" : "opacity-0 group-hover:opacity-60"}`}>
                                                {fileSort?.key === "modified" ? fileSort.direction === "asc" ? "arrow_upward" : "arrow_downward" : "unfold_more"}
                                            </span>
                                        </button>
                                    </div>
                                    <div role="columnheader"
                                        aria-sort={fileSort?.key === "total_parts" ? (fileSort.direction === "asc" ? "ascending" : "descending") : "none"}>
                                        <button type="button" onClick={() => onSortFiles?.("total_parts")}
                                            className="group inline-flex items-center gap-1 rounded-sm text-left text-xs font-medium text-[#a8b5ad] transition-colors hover:text-[#3ecf8e] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#3ecf8e]"
                                            aria-label={fileSort?.key === "total_parts" ? `Sort by Total Parts, currently ${fileSort.direction === "asc" ? "ascending" : "descending"}` : "Sort by Total Parts"}>
                                            Total Parts
                                            <span className={`material-symbols-outlined text-[14px] ${fileSort?.key === "total_parts" ? "opacity-100 text-[#3ecf8e]" : "opacity-0 group-hover:opacity-60"}`}>
                                                {fileSort?.key === "total_parts" ? fileSort.direction === "asc" ? "arrow_upward" : "arrow_downward" : "unfold_more"}
                                            </span>
                                        </button>
                                    </div>
                                    <div aria-hidden="true"/>
                                </div>

                            {filteredFiles.map((file, index) => {
                                const {icon, color} = getFileIcon(file.name);
                                const totalPartsValue = file.total_parts
                                    ?? file.totalParts
                                    ?? file.part_count
                                    ?? file.parts_count
                                    ?? (Array.isArray(file.links) ? file.links.length : undefined)
                                    ?? (Array.isArray(file.flinks) ? file.flinks.length : undefined);
                                const parsedTotalParts = totalPartsValue == null ? Number.NaN : Number(totalPartsValue);
                                const totalParts = Number.isFinite(parsedTotalParts) ? Math.max(0, Math.trunc(parsedTotalParts)) : null;
                                const isLast = index === filteredFiles.length - 1;
                                const itemKey = `file:${file.id}`;
                                const isSelected = selectedItems.has(itemKey);
                                const selectionItem = {
                                    key: itemKey,
                                    type: "file",
                                    id: file.id,
                                    name: file.name,
                                    directory: file.directory || "",
                                    is_deleted: Boolean(file.is_deleted),
                                    object: file
                                };

                                return (<div
                                    key={file.id}
                                    data-selection-id={itemKey}
                                    draggable={false}
                                    onMouseDown={(event) => beginMoveDrag(event, selectionItem)}
                                    onTouchStart={(event) => handleTouchItemStart(event, selectionItem)}
                                    onDragStart={(event) => {
                                        event.preventDefault();
                                        event.stopPropagation();
                                    }}
                                    onClick={(event) => handleSelectItem(selectionItem, event)}
                                    onContextMenu={(event) => handleItemContextMenu(event, selectionItem)}
                                    onDoubleClick={(event) => {
                                        if (isTrash || suppressClickRef.current) return;
                                        event.preventDefault();
                                        openSelectedItem(selectionItem);
                                    }}
                                    className={`group relative grid min-w-0 grid-cols-[minmax(0,1fr)_36px] items-center gap-3 px-3 py-3 select-none cursor-default transition-all duration-200 ease-out motion-reduce:transition-none sm:min-w-[1100px] sm:grid-cols-[64px_minmax(280px,3fr)_135px_110px_150px_100px_36px] sm:px-4 sm:py-2.5 ${isSelected ? "bg-[#3ecf8e]/[0.08] ring-1 ring-inset ring-[#3ecf8e]/35" : "hover:bg-[#232323]"} ${isLast ? "" : "border-b border-[#2e2e2e]"}`}
                                    style={draggingKeys.has(itemKey) ? {
                                        opacity: 0, transform: "scale(0.995)", pointerEvents: "none",
                                    } : undefined}
                                >
                                    {/* Sequential database ID, displayed without zero padding. */}
                                    <div className="hidden font-mono text-xs tabular-nums text-[#898989] sm:block">
                                        {file.id ?? "—"}
                                    </div>

                                    {/* File name and type */}
                                    <div className="flex min-w-0 items-center gap-3">
                                        <span className={`material-symbols-outlined shrink-0 text-[18px] ${color}`} aria-hidden="true">
                                            {icon}
                                        </span>
                                        <div className="min-w-0">
                                            {isTrash ? (<p className="truncate text-sm text-[#fafafa]" title={file.name}>{file.name}</p>) : (<button
                                                type="button"
                                                draggable={false}
                                                title={file.name}
                                                className="block max-w-full select-none truncate text-left text-sm text-[#fafafa] transition-colors hover:text-white"
                                            >
                                                {file.name}
                                            </button>)}
                                            <p className="mt-1 flex min-w-0 flex-wrap gap-x-2 gap-y-0.5 text-[11px] text-[#858585] sm:hidden">
                                                <span>ID {file.id ?? "—"}</span>
                                                <span>{formatFileSize(file.size)}</span>
                                                <span>{formatDate(file.modified_at)}</span>
                                                <span>{totalParts == null ? "Parts —" : `${totalParts} parts`}</span>
                                                {file.description && <span className="text-[#b1c2b7]">{file.description}</span>}
                                            </p>
                                        </div>
                                    </div>

                                    {/* Content description */}
                                    <div className="hidden min-w-0 truncate text-xs tabular-nums text-[#a8b5ad] sm:block" title={file.description || "Metadata unavailable"}>{file.description || "—"}</div>
                                    {/* File size */}
                                    <div className="hidden font-mono text-xs tabular-nums text-[#898989] sm:block">
                                        {formatFileSize(file.size)}
                                    </div>

                                    {/* Last modified */}
                                    <div className="hidden text-xs tabular-nums text-[#898989] sm:block">
                                        {formatDate(file.modified_at)}
                                    </div>

                                    {/* Number of provider chunks */}
                                    <div className="hidden font-mono text-xs tabular-nums text-[#898989] sm:block">
                                        {totalParts ?? "—"}
                                    </div>

                                    {/* Per-file options */}
                                    <div
                                        data-selection-ignore
                                        onClick={(event) => event.stopPropagation()}
                                        onDoubleClick={(event) => event.stopPropagation()}
                                        className="flex justify-end">
                                        <button
                                            type="button"
                                            onClick={(event) => handleItemMenuButton(event, selectionItem)}
                                            onContextMenu={(event) => {
                                                event.preventDefault();
                                                event.stopPropagation();
                                            }}
                                            title={isTrash ? "File options" : "File options"}
                                            aria-label={`Options for file ${file.name}`}
                                            className={iconBtn}
                                        >
                                            <span className="material-symbols-outlined text-[18px]">more_vert</span>
                                        </button>
                                    </div>
                                </div>);
                            })}
                            </div>
                        </div>
                    </div>))}
                </>)}
                {marquee && (<div
                    aria-hidden="true"
                    className="pointer-events-none absolute z-30 rounded-sm border border-[#3ecf8e] bg-[#3ecf8e]/15"
                    style={{left: marquee.left, top: marquee.top, width: marquee.width, height: marquee.height}}
                />)}
            </div>
        </main>
    </div>);
}
