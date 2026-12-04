import {Component, useEffect, useLayoutEffect, useRef, useState} from "react";
import {BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams} from "react-router-dom";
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
import {installTopEdgeRefresh, finishReloadIndicator} from "./pullToRefresh.js";
import {syncClipboardCache} from "./pages/dashboard/clipboardCache.js";
import {androidBackAction, historyIndex, previewReturnAction} from "./androidBackNavigation.js";
import {dismissTopModal, installModalBack, syncModalBackHistory} from "./useModalBack.js";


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
class PreviewBoundary extends Component {
    state = {route: this.props.route, error: null};
    static getDerivedStateFromProps(props, state) {
        return props.route !== state.route ? {route: props.route, error: null} : null;
    }
    static getDerivedStateFromError(error) { return {error}; }
    componentDidCatch(error) { console.error("File preview failed:", error); }
    render() {
        if (!this.props.visible) return null;
        if (!this.state.error) return this.props.children;
        return <div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-4 bg-[#111713] text-white">
            <p>Could not display this preview.</p>
            <button type="button" className="rounded border border-[#3ecf8e] px-4 py-2" onClick={this.props.onClose}>Back to files</button>
        </div>;
    }
}

function PersistentRoutePages() {
    const location = useLocation();
    const navigate = useNavigate();
    useLayoutEffect(installModalBack, []);
    useLayoutEffect(() => { syncModalBackHistory(); }, [location]);
    useEffect(() => {
        if (!window.AndroidTransfers) return undefined;
        const openPendingLink = () => {
            const route = window.__storeLimitlessPendingLink;
            delete window.__storeLimitlessPendingLink;
            if (typeof route === "string" && route.startsWith("/") && !route.startsWith("//")) {
                navigate(route);
            }
        };
        window.addEventListener("storelimitless:app-link", openPendingLink);
        // Native delivery may precede React bootstrap (e.g. tunnel discovery).
        openPendingLink();
        return () => window.removeEventListener("storelimitless:app-link", openPendingLink);
    }, [navigate]);
    const isDashboardRoute = location.pathname === "/home" || location.pathname.startsWith("/home/");
    const viewRouteMatch = location.pathname.match(/^\/(?:view|s)\/([^/]+)\/?$/);
    const isViewRoute = Boolean(viewRouteMatch);
    const isShortShareRoute = /^\/s\/[^/]+\/?$/.test(location.pathname);
    const isPublicViewRoute = isViewRoute && (
        isShortShareRoute
        || new URLSearchParams(location.search).has("public_token")
        || !/^\d+$/.test(decodeURIComponent(viewRouteMatch[1]))
    );
    const [videoFullscreen, setVideoFullscreen] = useState(false);
    const [hasSession, setHasSession] = useState(() => Boolean(getToken()));
    const [keepDashboardMounted, setKeepDashboardMounted] = useState(() => Boolean(getToken()) && isDashboardRoute);
    // Read the token directly during render so route guards never see stale React session state.
    const hasStoredSession = Boolean(getToken());
    // The current document is the history floor on a cold app launch, even
    // when the stored session redirects / to /home without a user gesture.
    const backSession = useRef({
        authenticated: hasStoredSession,
        floor: historyIndex(window.history.state),
        pending: false,
    });

    useLayoutEffect(() => {
        if (!window.AndroidTransfers) return undefined;
        const session = backSession.current;
        if (session.authenticated !== hasStoredSession) {
            session.authenticated = hasStoredSession;
            session.pending = true;
        }
        // A manual login/logout starts a new history boundary. Wait for its
        // destination to commit, rather than making the login form reachable
        // by Back or revisiting private routes after logout.
        if (session.pending && (
            hasStoredSession
                ? location.pathname === "/home"
                : ["/", "/login", "/signup"].includes(location.pathname)
        )) {
            session.floor = historyIndex(window.history.state);
            session.pending = false;
        }
        const handleBack = () => {
            if (dismissTopModal()) return true;
            const action = androidBackAction({
                pathname: location.pathname,
                search: location.search,
                state: location.state,
                index: historyIndex(window.history.state),
                floor: session.pending ? null : session.floor,
                authenticated: hasStoredSession,
            });
            if (action.type === "history") {
                navigate(-1);
                return true;
            }
            if (action.type === "route") {
                navigate(action.to, {replace: true});
                return true;
            }
            return false;
        };
        window.__storeLimitlessHandleBack = handleBack;
        return () => {
            if (window.__storeLimitlessHandleBack === handleBack) {
                delete window.__storeLimitlessHandleBack;
            }
        };
    }, [hasStoredSession, location, navigate]);

    const shouldMountDashboard = hasStoredSession && (keepDashboardMounted || isDashboardRoute || location.pathname === "/upload");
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
        {shouldMountDashboard && <DashboardPage active={isDashboardRoute} hideUploadTray={isViewRoute && videoFullscreen}/>}
        <PreviewBoundary route={`${location.pathname}${location.search}`} visible={shouldMountView} onClose={() => {
            const action = previewReturnAction(location.state, historyIndex(window.history.state), hasStoredSession ? "/home" : "/");
            if (action.type === "history") navigate(-1);
            else navigate(action.to, {replace: true});
        }}>
            {shouldMountView && <ViewFile key={`${location.pathname}${location.search}`} active={isViewRoute} onVideoFullscreenChange={setVideoFullscreen}/>}
        </PreviewBoundary>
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
    useEffect(() => {
        finishReloadIndicator();
        return installTopEdgeRefresh();
    }, []);

    return (<ThemeProvider>
        <BrowserRouter>
            <PersistentRoutePages/>
        </BrowserRouter>
    </ThemeProvider>);
}

export default App;