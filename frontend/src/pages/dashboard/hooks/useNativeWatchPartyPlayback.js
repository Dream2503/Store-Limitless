import {useEffect, useEffectEvent, useRef} from "react";
import {partyId} from "../watchPartyApi.js";
import {createGuestSyncState, synchronizeGuest} from "./watchPartySync.js";

/** Adapt the native Media3 timeline to the same guest correction policy as HTML media. */
export function nativeTimeline(state, bridge) {
    let position = Number(state.currentTime) || 0;
    let paused = !state.playWhenReady;
    let rate = Number(state.playbackRate) || 1;
    const duration = Number(state.duration) || 0;
    const bufferedEnd = Math.max(position, Number(state.bufferedPosition) || position);
    return {
        duration, ended: Boolean(state.ended), seeking: false,
        readyState: duration <= 0 ? 0 : state.ready ? 4 : 1,
        buffered: {length: bufferedEnd > position ? 1 : 0, start: () => position, end: () => bufferedEnd},
        get currentTime() { return position; },
        set currentTime(value) { position = value; bridge.seekNativeVideo(value); },
        get paused() { return paused; },
        pause() { paused = true; bridge.pauseNativeVideo(); },
        play() { paused = false; bridge.playNativeVideo(); },
        get playbackRate() { return rate; },
        set playbackRate(value) { rate = value; bridge.setNativeVideoPlaybackRate(value); },
    };
}

/** Hosts publish actual Media3 position/rate/seek events; guests obey host state. */
export default function useNativeWatchPartyPlayback(stateRef, bridge, party, active, tracks, streamUrl) {
    const history = useRef(null);
    const roomId = party?.roomId;
    const owner = Boolean(party?.owner);
    const tick = useEffectEvent(() => {
        const state = stateRef.current;
        const memory = history.current;
        if (!party || !state || !memory || !state.duration) return;
        if (party.owner) {
            if (!memory.initialized) {
                const initial = Math.min(state.duration, Number(party.state?.position) || 0);
                memory.initialized = true;
                memory.serial = state.seekSerial;
                if (Math.abs(state.currentTime - initial) > 0.25) {
                    bridge.seekNativeVideo(initial);
                    return;
                }
            }
            if (state.seekSerial !== memory.serial) {
                memory.serial = state.seekSerial;
                memory.seekId = partyId();
            }
            // Check local Media3 state frequently, but send only on a control
            // transition or heartbeat. Do not create a network polling loop.
            const signature = JSON.stringify([Boolean(state.playing), Boolean(state.playWhenReady),
                Boolean(state.buffering), Boolean(state.ended), state.playbackRate, memory.seekId, tracks]);
            const now = performance.now();
            if (signature === memory.signature && now - memory.lastPublish < 1500) return;
            memory.signature = signature;
            memory.lastPublish = now;
            party.publish({
                position: Math.max(0, Number(state.currentTime) || 0),
                playing: Boolean(state.playing) && !state.ended,
                buffering: Boolean(state.playWhenReady && state.buffering && !state.ended),
                rate: Math.max(0.25, Math.min(2, Number(state.playbackRate) || 1)),
                seek_id: memory.seekId, tracks,
            });
        } else {
            if (!party.state) return;
            const video = nativeTimeline(state, bridge);
            const age = Math.max(0, (performance.now() - party.receivedAt) / 1000);
            if (synchronizeGuest(video, party.state, age, party.connected, memory.guest, performance.now())) {
                const now = performance.now();
                if (now - memory.lastPlayCommand >= 1000) {
                    memory.lastPlayCommand = now;
                    video.play();
                }
            }
        }
    });

    useEffect(() => {
        if (!roomId || !active || !bridge) return;
        history.current = {initialized:false, serial:null, seekId:null, guest:createGuestSyncState(), signature:null, lastPublish:-Infinity, lastPlayCommand:-Infinity};
        const timer = window.setInterval(tick, owner ? 250 : 500);
        return () => {
            window.clearInterval(timer);
            history.current = null;
        };
    }, [roomId, owner, active, bridge, streamUrl]);

    useEffect(() => {
        if (active && !owner && history.current) tick();
    }, [active, owner, party?.receivedAt, party?.connected]);
}
