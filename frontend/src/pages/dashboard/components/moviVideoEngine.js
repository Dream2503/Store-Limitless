// Lazy-load the pinned standalone build, as the Shaka loader already does.
const MOVI_URL = "https://cdn.jsdelivr.net/npm/movi-player@0.4.1/dist/player.js";
let modulePromise;

export function loadMovi() {
    if (!modulePromise) {
        modulePromise = import(/* @vite-ignore */ MOVI_URL).then(module => {
            if (typeof module.MoviPlayer !== "function") throw new Error("Movi API unavailable");
            return module.MoviPlayer;
        }).catch(error => { modulePromise = null; throw error; });
    }
    return modulePromise;
}

export function moviTrackGroups(player, selected) {
    const groups = {audio: [], video: [], text: []};
    for (const [kind, tracks] of [["audio", player.getAudioTracks()], ["video", player.getVideoTracks()], ["text", player.getSubtitleTracks()]]) {
        groups[kind] = tracks.map((track, index) => ({
            id: String(track.id), groupIndex: 0, trackIndex: track.id,
            label: track.title || track.label || track.name || (track.language && track.language !== "und" ? track.language : kind === "text" ? "Subtitle " + (index + 1) : kind === "audio" ? "Audio " + (index + 1) : "Video " + (index + 1)),
            language: track.language || "", codec: track.codec || "",
            selected: selected[kind] === track.id,
            supported: kind !== "video" || index === 0,
            reason: kind === "video" && index !== 0 ? "Multiple video tracks require the fallback engine." : "",
        }));
    }
    return groups;
}

export function createMoviTransport(player, onFailure, publish) {
    let closed = false, ready = false, intendedPlaying = false, seeking = false;
    let pendingSeek = null, selected = {};
    let trackOperation = Promise.resolve();
    const report = error => { if (!closed) onFailure(error); };
    const refresh = () => {
        if (closed || !ready) return;
        try { publish(selected, intendedPlaying); } catch (error) { report(error); }
    };
    const seekLoop = async () => {
        if (seeking || closed || !ready) return;
        seeking = true;
        try {
            while (pendingSeek !== null && !closed) {
                const time = pendingSeek;
                pendingSeek = null;
                await player.seek(Math.max(0, Math.min(player.getDuration(), time)));
                refresh();
            }
        } catch (error) { report(error); }
        finally { seeking = false; }
    };
    return {
        setReady(selection) { selected = {...selection}; ready = true; refresh(); },
        isReady: () => ready && !closed,
        isPlaying: () => intendedPlaying,
        isSeeking: () => seeking,
        close() { closed = true; pendingSeek = null; },
        refresh,
        playNativeVideo() {
            if (!ready || closed || intendedPlaying) return;
            intendedPlaying = true;
            refresh();
            void (async () => {
                if (player.getState() === "ended") await player.seek(0);
                if (!closed && intendedPlaying) await player.play();
                if (!closed && !intendedPlaying) player.pause();
            })().catch(report);
        },
        pauseNativeVideo() {
            if (!ready || closed) return;
            intendedPlaying = false;
            try { player.pause(); refresh(); } catch (error) { report(error); }
        },
        seekNativeVideo(time) {
            if (!ready || closed || !Number.isFinite(time)) return;
            pendingSeek = time;
            void seekLoop();
        },
        setNativeVideoVolume(volume, muted) {
            if (closed) return;
            try {
                player.setVolume(Math.max(0, Math.min(2, volume)));
                player.setMuted(Boolean(muted));
            } catch (error) { report(error); }
        },
        setNativeVideoPlaybackRate(rate) {
            if (!closed) try { player.setPlaybackRate(rate); } catch (error) { report(error); }
        },
        selectTrack(kind, id) {
            const task = trackOperation.catch(() => {}).then(async () => {
                if (!ready || closed || kind === "video") return false;
                const ok = await (kind === "audio" ? player.selectAudioTrack(id) : player.selectSubtitleTrack(id));
                if (!ok || closed) return false;
                selected[kind] = id;
                refresh();
                return true;
            }).catch(error => { report(error); return false; });
            trackOperation = task;
            return task;
        },
        ended() { intendedPlaying = false; refresh(); },
    };
}
