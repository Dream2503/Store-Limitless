import {useEffect, useEffectEvent, useRef, useState} from "react";
import {partyId} from "../watchPartyApi.js";
import {createGuestSyncState, synchronizeGuest} from "./watchPartySync.js";

/** Share the existing HTML/Shaka timeline without replacing the media source. */
export default function useWatchPartyPlayback(videoRef, party, active, tracks) {
    const roomId = party?.roomId;
    const owner = Boolean(party?.owner);
    const [needsGesture, setNeedsGesture] = useState(false);
    const blocked = useRef(false);
    const attempting = useRef(false);
    const initialized = useRef(false);
    const seekId = useRef(null);
    const history = useRef(null);
    const hostStall = useRef(null);
    const lastPublished = useRef(null);

    const publish = useEffectEvent(() => {
        const video = videoRef.current;
        if (!video || !party?.owner || video.readyState < 1 || video.seeking) return;
        if (!initialized.current) {
            initialized.current = true;
            const initial = party.state?.position || 0;
            // Reopening an active room restores the saved position, paused,
            // rather than silently starting a movie in a new host tab.
            if (video.paused && initial > 0.2 && Number.isFinite(video.duration)) {
                video.currentTime = Math.min(video.duration, initial);
            }
        }
        const now = performance.now();
        const stalled = !video.paused && !video.ended && video.readyState < 3;
        if (stalled) hostStall.current ??= now;
        else hostStall.current = null;
        // Suppress very short readiness transitions; a deliberate pause or
        // completed seek must still be transmitted immediately.
        if (stalled && now - hostStall.current < 600 &&
            lastPublished.current?.seek_id === seekId.current) return;
        const state = {
            position: Math.max(0, video.currentTime || 0),
            playing: !video.paused && !video.ended && !stalled,
            buffering: stalled,
            seek_id: seekId.current,
            tracks,
            rate: Math.max(0.25, Math.min(2, video.playbackRate || 1)),
        };
        const signature = JSON.stringify([state.playing, state.buffering, state.seek_id, state.rate, state.tracks]);
        if (lastPublished.current?.signature === signature && now - lastPublished.current.at < 1200) return;
        lastPublished.current = {...state, signature, at: now};
        party.publish(state);
    });

    const follow = useEffectEvent(() => {
        const video = videoRef.current;
        const state = party?.state;
        if (!video || !state || party.owner) return;
        const age = Math.max(0, (performance.now() - party.receivedAt) / 1000);
        const shouldPlay = synchronizeGuest(video, state, age, party.connected, history.current, performance.now());
        if (shouldPlay && !blocked.current && !attempting.current) {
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
        seekId.current = null;
        history.current = createGuestSyncState();
        hostStall.current = null;
        lastPublished.current = null;
        const update = event => {
            if (owner) {
                if (event?.type === "seeked") seekId.current = partyId();
                publish();
            } else follow();
        };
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

    // Apply newly pushed state immediately rather than waiting for the
    // local drift-correction timer. The timer still covers buffering.
    useEffect(() => {
        if (active && !owner && history.current) follow();
    }, [active, owner, party?.receivedAt, party?.connected]);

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
