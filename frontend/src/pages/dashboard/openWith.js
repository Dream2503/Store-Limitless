import {getFileKind} from "./utils.js";
import {getPreviewUrl} from "./components/previewShared.jsx";

/** Android resolves installed apps; only a signed file URL crosses the bridge. */
export async function openFileWith({fileId,publicToken=null,name,mime=""}) {
    const bridge=window.AndroidTransfers;
    if(typeof bridge?.openExternalFile!=="function") throw Error("Open with requires the updated Android app.");
    const url=await getPreviewUrl(fileId,publicToken);
    const kind=getFileKind(name);
    bridge.openExternalFile(url,String(name||"file"),String(mime||""),kind==="video"||kind==="audio");
}
