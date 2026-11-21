import {useMemo} from "react";

/** Search the already-loaded in-memory file and folder caches without network calls. */
export default function useGlobalFileSearch(searchQuery, activeTab, files, folders) {
    const query = searchQuery.trim().toLocaleLowerCase();
    const searchResults = useMemo(() => {
        if (!query) return [];
        return (Array.isArray(files) ? files : [])
            .filter((file) => {
                if (!file || !file.name || file.name === ".__folder__") return false;
                if (activeTab === "trash" ? !file.is_deleted : file.is_deleted) return false;
                return file.name.toLocaleLowerCase().includes(query);
            })
            .map((file) => ({
                ...file, directory: file.directory || "", is_deleted: Boolean(file.is_deleted),
            }));
    }, [query, activeTab, files]);

    const folderSearchResults = useMemo(() => {
        if (!query) return [];
        return (Array.isArray(folders) ? folders : [])
            .filter((folder) => {
                if (!folder || typeof folder.path !== "string") return false;
                if (activeTab === "trash" ? !folder.is_deleted : folder.is_deleted) return false;

                const folderName = folder.path.split("/").filter(Boolean).at(-1) || folder.path;
                return folderName.toLocaleLowerCase().includes(query);
            })
            .sort((left, right) => {
                const leftName = left.path.split("/").filter(Boolean).at(-1) || left.path;
                const rightName = right.path.split("/").filter(Boolean).at(-1) || right.path;
                return leftName.localeCompare(rightName, undefined, {sensitivity: "base"}) || left.path.localeCompare(right.path);
            })
            .map((folder) => ({...folder, is_deleted: Boolean(folder.is_deleted)}));
    }, [query, activeTab, folders]);

    return {searchResults, folderSearchResults, searchLoading: false, searchError: ""};
}
