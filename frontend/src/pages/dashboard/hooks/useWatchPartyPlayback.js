import {useEffect, useEffectEvent, useRef, useState} from "react";

/** Share the existing HTML/Shaka timeline without replacing the media source. */
export default function useWatchPartyPlayback(videoRef, party, active) {
    const roomId = party?.roomId;
    const owner = Boolean(party?.owner);
    const [needsGesture, setNeedsGesture] = useState(false);
    const blocked = useRef(false);
    const attempting = useRef(false);
    const initialized = useRef(false);

    const publish = useEffectEvent(() => {
        const video = videoRef.current;
        if (!video || !party?.owner || video.readyState < 1) return;
        if (!initialized.current) {
            initialized.current = true;
            const initial = party.state?.position || 0;
            // Reopening an active room restores the saved position, paused,
            // rather than silently starting a movie in a new host tab.
            if (video.paused && initial > 0.2 && Number.isFinite(video.duration)) {
                video.currentTime = Math.min(video.duration, initial);
            }
        }
        party.publish({
            position: Math.max(0, video.currentTime || 0),
            playing: !video.paused && !video.ended && !video.seeking && video.readyState >= 3,
            rate: Math.max(0.25, Math.min(2, video.playbackRate || 1)),
        });
    });

    const follow = useEffectEvent(() => {
        const video = videoRef.current;
        const state = party?.state;
        if (!video || !state || party.owner) return;
        const age = Math.max(0, (performance.now() - party.receivedAt) / 1000);
        if (!party.connected || age > 6) {
            if (!video.paused) video.pause();
            return;
        }
        if (!state.playing && !video.paused) video.pause();
        if (video.readyState < 1 || video.seeking) return;
        const end = Number.isFinite(video.duration) ? video.duration : Infinity;
        const position = Math.min(end, Math.max(0, state.position + (state.playing ? age * state.rate : 0)));
        if (video.playbackRate !== state.rate) video.playbackRate = state.rate;
        if (Math.abs(video.currentTime - position) > (state.playing ? 0.9 : 0.2)
            && (video.paused || video.readyState >= 3 || !initialized.current)) {
            video.currentTime = position;
        }
        initialized.current = true;
        if (!state.playing || position >= end) return;
        if (video.paused && !blocked.current && !attempting.current) {
            attempting.current = true;
            void video.play().then(() => setNeedsGesture(false)).catch(error => {
                if (error?.name === "NotAllowedError") {
                    blocked.current = true;
                    setNeedsGesture(true);
                }
            }).finally(() => { attempting.current = false; });
        }
    });

    useEffect(() => {
        if (!roomId || !active) return;
        const video = videoRef.current;
        if (!video) return;
        initialized.current = false;
        const update = () => { if (owner) publish(); else follow(); };
        const events = owner
            ? ["loadedmetadata", "play", "pause", "seeking", "seeked", "ratechange", "waiting", "playing", "ended", "canplay"]
            : ["loadedmetadata", "canplay"];
        events.forEach(name => video.addEventListener(name, update));
        const interval = window.setInterval(update, owner ? 1500 : 500);
        update();
        return () => {
            window.clearInterval(interval);
            events.forEach(name => video.removeEventListener(name, update));
        };
    }, [roomId, owner, active, videoRef]);

    const enablePlayback = () => {
        const video = videoRef.current;
        if (!video || owner || !party?.connected || !party?.state?.playing) return;
        blocked.current = false;
        // The play call must happen within the user's gesture for mobile web.
        void video.play().then(() => setNeedsGesture(false)).catch(() => {
            blocked.current = true;
            setNeedsGesture(true);
        });
    };
    return {needsGesture, enablePlayback};
}
