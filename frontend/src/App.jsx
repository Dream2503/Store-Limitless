import {useEffect, useState} from "react";
import {BrowserRouter, Navigate, Route, Routes, useLocation, useSearchParams} from "react-router-dom";
import Auth from "./pages/Auth.jsx";
import Landing from "./pages/Landing.jsx";
import Guide from "./pages/Guide.jsx";
import DashboardPage from "./pages/Dashboard.jsx";
import UploadPage from "./pages/dashboard/components/UploadModal.jsx";
import ViewFile from "./pages/dashboard/components/ViewFile.jsx";
import PublicFolder from "./pages/PublicFolder.jsx";
import UploadTrayPage from "./pages/dashboard/components/UploadTrayPage.jsx";
import ClipboardPage from "./pages/dashboard/components/ClipboardPage.jsx";
import {AUTH_SESSION_END_EVENT, AUTH_SESSION_START_EVENT, getToken} from "./pages/dashboard/utils.js";
import {ThemeProvider} from "./ThemeContext.jsx";
import {syncClipboardCache} from "./pages/dashboard/clipboardCache.js";


/**
 * Reload the current page after a deliberate downward touch pull at the top
 * of the entire scroll chain, including nested scroll areas.
 */
function installTopEdgeRefresh() {
    // Pull-to-refresh is a phone gesture, not a desktop trackpad/mouse interaction.
    // Keep the listener entirely off desktop and coarse-pointer devices with a
    // viewport wider than a typical phone.
    const mobilePhoneQuery = window.matchMedia("(max-width: 767px) and (pointer: coarse)");
    let listenersInstalled = false;
    let touchStartY = 0;
    let touchStartX = 0;
    let touchDistance = 0;
    let touchEligible = false;
    let touchTriggered = false;

    const isAtTopOfScrollChain = (target) => {
        let element = target instanceof Element ? target : null;

        while (element) {
            const style = window.getComputedStyle(element);
            const canScrollY = /(auto|scroll|overlay)/.test(style.overflowY)
                && element.scrollHeight > element.clientHeight + 1;

            if (canScrollY && element.scrollTop > 1) return false;
            element = element.parentElement;
        }

        return window.scrollY <= 1
            && document.documentElement.scrollTop <= 1
            && document.body.scrollTop <= 1;
    };

    const refresh = () => {
        window.location.reload();
    };

    const handleTouchStart = (event) => {
        if (event.touches.length !== 1 || (event.target instanceof Element && event.target.closest(".ytp-player, [role=dialog]"))) {
            touchEligible = false;
            return;
        }

        touchStartY = event.touches[0].clientY;
        touchStartX = event.touches[0].clientX;
        touchDistance = 0;
        touchTriggered = false;
        touchEligible = isAtTopOfScrollChain(event.target);
    };

    const handleTouchMove = (event) => {
        if (!touchEligible || event.touches.length !== 1 || touchTriggered) return;

        touchDistance = event.touches[0].clientY - touchStartY;

        const horizontal = Math.abs(event.touches[0].clientX - touchStartX);
        if (touchDistance < 0 || horizontal > 20 && horizontal > Math.abs(touchDistance) || !isAtTopOfScrollChain(event.target)) {
            touchEligible = false;
            return;
        }

        if (touchDistance >= 110 && touchDistance > horizontal * 1.6) touchTriggered = true;
    };

    const handleTouchEnd = () => {
        if (touchEligible && touchTriggered) refresh();
        touchEligible = false;
        touchTriggered = false;
        touchDistance = 0;
    };

    const cancelTouchRefresh = () => {
        touchEligible = false;
        touchTriggered = false;
        touchDistance = 0;
    };

    const addTouchListeners = () => {
        if (listenersInstalled) return;
        listenersInstalled = true;
        window.addEventListener("touchstart", handleTouchStart, {passive: true});
        window.addEventListener("touchmove", handleTouchMove, {passive: true});
        window.addEventListener("touchend", handleTouchEnd, {passive: true});
        window.addEventListener("touchcancel", cancelTouchRefresh, {passive: true});
    };

    const removeTouchListeners = () => {
        if (!listenersInstalled) return;
        listenersInstalled = false;
        window.removeEventListener("touchstart", handleTouchStart);
        window.removeEventListener("touchmove", handleTouchMove);
        window.removeEventListener("touchend", handleTouchEnd);
        window.removeEventListener("touchcancel", cancelTouchRefresh);
        touchEligible = false;
        touchTriggered = false;
        touchDistance = 0;
    };

    const syncDeviceListeners = () => {
        if (mobilePhoneQuery.matches) addTouchListeners();
        else removeTouchListeners();
    };

    syncDeviceListeners();
    mobilePhoneQuery.addEventListener("change", syncDeviceListeners);

    return () => {
        mobilePhoneQuery.removeEventListener("change", syncDeviceListeners);
        removeTouchListeners();
    };
}

/**
 * Convert a stored folder path into the dashboard route format.
 * @param {string} directory
 * @returns {string}
 */
function directoryToRoute(directory) {
    const segments = (directory || "/home").split("/").filter(Boolean);
    const relativeSegments = segments[0] === "home" ? segments.slice(1) : segments;
    return `/home${relativeSegments.length ? `/${relativeSegments.map(encodeURIComponent).join("/")}` : ""}`;
}

/**
 * Redirect legacy dashboard URLs to the corresponding folder route.
 * @returns {import("react").ReactElement}
 */
function LegacyDashboardRedirect() {
    const [searchParams] = useSearchParams();
    return <Navigate to={directoryToRoute(searchParams.get("directory") || "/home")} replace/>;
}

/**
 * Declare the client-side routes for authentication, browsing, uploading, and previews.
 * @returns {import("react").ReactElement}
 */
/**
 * Keep download-owning pages mounted after their first visit. React Router still
 * changes the visible route, but an active transfer is no longer aborted merely
 * because its page component would otherwise unmount.
 */
function PersistentRoutePages() {
    const location = useLocation();
    const isDashboardRoute = location.pathname === "/home" || location.pathname.startsWith("/home/");
    const viewRouteMatch = location.pathname.match(/^\/(?:view|s)\/([^/]+)\/?$/);
    const isViewRoute = Boolean(viewRouteMatch);
    const isShortShareRoute = /^\/s\/[^/]+\/?$/.test(location.pathname);
    const isPublicViewRoute = isViewRoute && (
        isShortShareRoute
        || new URLSearchParams(location.search).has("public_token")
        || !/^\d+$/.test(decodeURIComponent(viewRouteMatch[1]))
    );
    const [hasSession, setHasSession] = useState(() => Boolean(getToken()));
    const [keepDashboardMounted, setKeepDashboardMounted] = useState(() => Boolean(getToken()) && isDashboardRoute);
    // Read the token directly during render so route guards never see stale React session state.
    const hasStoredSession = Boolean(getToken());
    const shouldMountDashboard = hasStoredSession && (keepDashboardMounted || isDashboardRoute);
    // The dashboard stays mounted to preserve its cached state and upload tray. A
    // file viewer is intentionally route-scoped: leaving it fully unmounts PDF.js,
    // media elements, and its full-screen layer before the directory is shown again.
    // Unlike the dashboard, the file viewer must exist only while its route is active.
    // Unmounting it releases PDF.js workers, canvas state, and media resources before
    // the cached dashboard is shown again.
    const shouldMountView = isViewRoute && (hasStoredSession || isPublicViewRoute);

    useEffect(() => {
        const syncSession = () => {
            const sessionActive = Boolean(getToken());
            setHasSession(sessionActive);
            if (!sessionActive) {
                // A new login must not revive a viewer that belonged to the previous session.
                setKeepDashboardMounted(false);
            }
        };
        const handleStorage = (event) => {
            if (event.key === "token" && !event.newValue) {
                window.dispatchEvent(new Event(AUTH_SESSION_END_EVENT));
            }
            syncSession();
        };

        window.addEventListener(AUTH_SESSION_START_EVENT, syncSession);
        window.addEventListener(AUTH_SESSION_END_EVENT, syncSession);
        window.addEventListener("storage", handleStorage);
        return () => {
            window.removeEventListener(AUTH_SESSION_START_EVENT, syncSession);
            window.removeEventListener(AUTH_SESSION_END_EVENT, syncSession);
            window.removeEventListener("storage", handleStorage);
        };
    }, []);

    useEffect(() => {
        setHasSession(Boolean(getToken()));
        if (hasSession && isDashboardRoute) setKeepDashboardMounted(true);
    }, [hasSession, isDashboardRoute, isViewRoute, isPublicViewRoute, location.pathname, location.search]);

    useEffect(() => {
        const syncClipboard = () => {
            const token = getToken();
            if (!token) return;
            void syncClipboardCache(token).catch((error) => {
                console.warn("Could not refresh the persistent account clipboard:", error);
            });
        };

        // A restored session gets a fresh snapshot at app startup; successful
        // logins trigger the same sync before the user opens the Clipboard page.
        syncClipboard();
        window.addEventListener(AUTH_SESSION_START_EVENT, syncClipboard);
        return () => window.removeEventListener(AUTH_SESSION_START_EVENT, syncClipboard);
    }, []);

    return (<>
        {shouldMountDashboard && <DashboardPage active={isDashboardRoute}/>}
        {shouldMountView && <ViewFile key={`${location.pathname}${location.search}`} active={isViewRoute}/>}
        <Routes>
            <Route path="/" element={hasStoredSession ? <Navigate to="/home" replace/> : <Landing/>}/>
            <Route path="/guide" element={<Guide/>}/>
            <Route path="/guide/:topic" element={<Guide/>}/>
            <Route path="/login" element={hasStoredSession ? <Navigate to="/home" replace/> : <Auth initialMode="login"/>}/>
            <Route path="/signup" element={hasStoredSession ? <Navigate to="/home" replace/> : <Auth initialMode="signup"/>}/>
            <Route path="/upload-tray" element={hasStoredSession ? <UploadTrayPage/> : <Navigate to="/" replace/>}/>
            <Route path="/clipboard" element={hasStoredSession ? <ClipboardPage/> : <Navigate to="/login" replace/>}/>
            <Route path="/dashboard" element={<LegacyDashboardRedirect/>}/>
            <Route path="/upload" element={hasStoredSession ? <UploadPage/> : <Navigate to="/" replace/>}/>
            <Route path="/home/*" element={hasStoredSession ? null : <Navigate to="/" replace/>}/>
            <Route path="/view/:fileId" element={!hasStoredSession && !isPublicViewRoute ? <Navigate to="/" replace/> : null}/>
            <Route path="/f/:shareId" element={<PublicFolder/>}/>
            <Route path="/s/:shareId" element={null}/>
        </Routes>
    </>);
}

function App() {
    useEffect(() => installTopEdgeRefresh(), []);

    return (<ThemeProvider>
        <BrowserRouter>
            <PersistentRoutePages/>
        </BrowserRouter>
    </ThemeProvider>);
}

export default App;