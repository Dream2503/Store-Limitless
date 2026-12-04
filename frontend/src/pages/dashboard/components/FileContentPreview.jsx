import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from "react";
import {API_URL} from "../../../api.js";
import {endAuthSession} from "../utils.js";
import {sourceLanguage, tokenizeSource} from "../sourceSyntax.js";

import {PreviewMessage, getPreviewUrl, selectAllPreviewContent} from "./previewShared.jsx";
import {PDFDocumentViewer} from "./PDFDocumentViewer.jsx";
export {PDFDocumentViewer} from "./PDFDocumentViewer.jsx";
export {MediaPreview} from "./MediaPreview.jsx";

// Keep the gutter on the same fixed-height logical lines as the textarea.
// Only render the visible numbers, even for a multi-megabyte source file.
const SOURCE_LINE_HEIGHT = 24;
const SOURCE_PADDING = 16;
// Use identical glyph metrics on the native textarea and the number gutter.
// A single font definition avoids browser form-control font differences.
const SOURCE_TYPOGRAPHY = {
    fontFamily: 'ui-monospace, "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace',
    fontSize: "14px",
    fontWeight: 400,
    fontStyle: "normal",
    lineHeight: SOURCE_LINE_HEIGHT + "px",
    letterSpacing: "normal",
    fontVariantNumeric: "normal",
    fontVariantLigatures: "none",
    WebkitTextSizeAdjust: "100%",
    textSizeAdjust: "100%",
};

function sourceLineStarts(text) {
    const starts = [0];
    for (let newline = text.indexOf("\n"); newline !== -1; newline = text.indexOf("\n", newline + 1)) {
        starts.push(newline + 1);
    }
    return starts;
}

function sourceCursorPosition(starts, offset) {
    let low = 0, high = starts.length;
    while (low + 1 < high) {
        const mid = Math.floor((low + high) / 2);
        if (starts[mid] <= offset) low = mid;
        else high = mid;
    }
    return {line: low + 1, column: offset - starts[low] + 1};
}

function sourceVisibleLines(total, scrollTop, viewportHeight) {
    const first = Math.max(0, Math.floor((scrollTop - SOURCE_PADDING) / SOURCE_LINE_HEIGHT) - 1);
    const last = Math.min(total, Math.max(first, Math.ceil((scrollTop + viewportHeight - SOURCE_PADDING) / SOURCE_LINE_HEIGHT) + 1));
    return {first: Math.min(first, total), last};
}

// Prism tokens are rendered as React text/spans, not injected HTML. Uploaded
// markup remains inert even when it contains scripts or event attributes.
function renderSourceTokens(tokens) {
    return tokens.map((token, index) => {
        if (typeof token === "string") return token;
        const aliases = Array.isArray(token.alias) ? token.alias : token.alias ? [token.alias] : [];
        return <span key={index} className={["token", token.type, ...aliases].join(" ")}>
            {Array.isArray(token.content) ? renderSourceTokens(token.content) : token.content}
        </span>;
    });
}

function SourceEditor({value, onChange, readOnly = false, fileName, resumeKey, resumeState, onResumeStateChange}) {
    const inputRef = useRef(null);
    const resumeRestoringRef = useRef(false);
    // Textarea selection offsets use LF-normalized text, including Windows
    // files. Normalization here is display-only; saving still uses the draft.
    const text = useMemo(() => value.replace(/\r\n?/g, "\n"), [value]);
    const starts = useMemo(() => sourceLineStarts(text), [text]);
    const [viewport, setViewport] = useState({top: 0, left: 0, height: 0, width: 0});
    const [caret, setCaret] = useState(0);
    const [composing, setComposing] = useState(false);
    const language = useMemo(() => sourceLanguage(fileName), [fileName]);
    const tokens = useMemo(() => composing ? null : tokenizeSource(text, language), [text, language, composing]);
    const highlighted = tokens !== null;
    const syntaxContent = useMemo(() => tokens ? renderSourceTokens(tokens) : null, [tokens]);

    const syncViewport = useCallback(() => {
        const input = inputRef.current;
        if (!input) return;
        const top = Math.max(0, input.scrollTop);
        const left = Math.max(0, input.scrollLeft);
        const height = input.clientHeight;
        const width = input.clientWidth;
        setViewport(previous => previous.top === top && previous.left === left &&
            previous.height === height && previous.width === width ? previous : {top, left, height, width});
    }, []);

    const syncCaret = useCallback(() => {
        const input = inputRef.current;
        if (!input) return;
        setCaret(input.selectionDirection === "backward" ? input.selectionStart : input.selectionEnd);
    }, []);

    useLayoutEffect(() => {
        syncViewport();
        syncCaret();
    }, [text, syncViewport, syncCaret]);

    useLayoutEffect(() => {
        const input = inputRef.current;
        if (!readOnly || !input) return;
        resumeRestoringRef.current = true;
        if (resumeState?.kind === "text") {
            const line = Math.max(1, Math.min(starts.length, Math.trunc(Number(resumeState.line) || 1)));
            input.scrollTop = Math.max(0, SOURCE_PADDING + (line - 1) * SOURCE_LINE_HEIGHT);
            const maxLeft = Math.max(0, input.scrollWidth - input.clientWidth);
            const leftRatio = Math.max(0, Math.min(1, Number(resumeState.scroll_left_ratio) || 0));
            input.scrollLeft = maxLeft * leftRatio;
        } else {
            input.scrollTop = 0;
            input.scrollLeft = 0;
        }
        syncViewport();
        const frame = window.requestAnimationFrame(() => {
            resumeRestoringRef.current = false;
            if (onResumeStateChange) {
                const maxLeft = Math.max(0, input.scrollWidth - input.clientWidth);
                onResumeStateChange({
                    kind: "text",
                    line: Math.max(1, Math.min(starts.length, Math.floor(Math.max(0, input.scrollTop - SOURCE_PADDING) / SOURCE_LINE_HEIGHT) + 1)),
                    line_count: starts.length,
                    scroll_left_ratio: maxLeft > 0 ? Math.max(0, Math.min(1, input.scrollLeft / maxLeft)) : 0,
                });
            }
        });
        return () => window.cancelAnimationFrame(frame);
    }, [onResumeStateChange, readOnly, resumeKey, resumeState, starts.length, syncViewport, text]);

    useLayoutEffect(() => {
        const input = inputRef.current;
        if (!input) return undefined;
        const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(syncViewport);
        observer?.observe(input);
        window.addEventListener("resize", syncViewport);
        // Touch selection handles and IME editing can move the caret without
        // generating a normal keyboard event.
        const selectionChanged = () => {
            if (document.activeElement === input) syncCaret();
        };
        document.addEventListener("selectionchange", selectionChanged);
        return () => {
            observer?.disconnect();
            window.removeEventListener("resize", syncViewport);
            document.removeEventListener("selectionchange", selectionChanged);
        };
    }, [syncViewport, syncCaret]);

    const position = sourceCursorPosition(starts, Math.max(0, Math.min(caret, text.length)));
    const {first, last} = sourceVisibleLines(starts.length, viewport.top, viewport.height);
    const digits = Math.max(2, String(starts.length).length);

    return <>
        <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden bg-[#111111]" style={SOURCE_TYPOGRAPHY}>
            <div aria-hidden="true"
                 className="relative shrink-0 select-none overflow-hidden border-r border-[#2e2e2e] bg-[#171717] text-[#b4b4b4]"
                 style={{...SOURCE_TYPOGRAPHY, width: (digits + 3) + "ch"}}>
                <div className="relative overflow-hidden" style={{height: viewport.height}}>
                    {Array.from({length: Math.max(0, last - first)}, (_, offset) => {
                        const index = first + offset;
                        return <div key={index} className={"absolute inset-x-0 pr-3 text-right " + (position.line === index + 1 ? "text-[#3ecf8e]" : "")}
                                    style={{...SOURCE_TYPOGRAPHY, top: SOURCE_PADDING + index * SOURCE_LINE_HEIGHT - viewport.top, height: SOURCE_LINE_HEIGHT}}>
                            {index + 1}
                        </div>;
                    })}
                </div>
            </div>
            <div className="relative flex min-h-0 min-w-0 flex-1">
                {highlighted && <div aria-hidden="true" className="source-syntax-layer pointer-events-none absolute left-0 top-0 select-none overflow-hidden"
                    style={{width: viewport.width, height: viewport.height}}>
                    <pre style={{...SOURCE_TYPOGRAPHY, position: "absolute", top: -viewport.top, left: -viewport.left,
                        margin: 0, padding: SOURCE_PADDING, whiteSpace: "pre", overflowWrap: "normal", tabSize: 4}}>
                        {syntaxContent}
                    </pre>
                </div>}
            <textarea
                ref={inputRef}
                aria-label={readOnly ? "File contents" : "Edit file content"}
                readOnly={readOnly}
                value={text}
                onKeyDown={event => {
                    // Keep select-all inside the source text, never the dashboard.
                    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") event.stopPropagation();
                }}
                onChange={readOnly ? undefined : event => {
                    onChange(event.target.value);
                    syncCaret();
                    syncViewport();
                }}
                onScroll={event => {
                    syncViewport();
                    const input = event.currentTarget;
                    if (!readOnly || resumeRestoringRef.current || !onResumeStateChange) return;
                    const maxLeft = Math.max(0, input.scrollWidth - input.clientWidth);
                    onResumeStateChange({
                        kind: "text",
                        line: Math.max(1, Math.min(starts.length, Math.floor(Math.max(0, input.scrollTop - SOURCE_PADDING) / SOURCE_LINE_HEIGHT) + 1)),
                        line_count: starts.length,
                        scroll_left_ratio: maxLeft > 0 ? Math.max(0, Math.min(1, input.scrollLeft / maxLeft)) : 0,
                    });
                }}
                onSelect={syncCaret}
                onKeyUp={syncCaret}
                onClick={syncCaret}
                onFocus={syncCaret}
                onCompositionStart={() => setComposing(true)}
                onCompositionEnd={() => { setComposing(false); syncCaret(); }}
                onBlur={() => setComposing(false)}
                wrap="off"
                spellCheck={false}
                autoCapitalize="off"
                autoComplete="off"
                autoCorrect="off"
                className={"relative min-h-0 min-w-0 flex-1 resize-none overflow-auto border-0 bg-[#111111] text-[#d4d4d4] outline-none focus:ring-1 focus:ring-inset focus:ring-[#3ecf8e]/40" + (highlighted ? " source-syntax-input" : "")}
                style={{...SOURCE_TYPOGRAPHY, padding: SOURCE_PADDING, margin: 0, whiteSpace: "pre", overflowWrap: "normal", tabSize: 4}}
            />
            </div>
        </div>
        <footer className="flex shrink-0 items-center justify-between gap-3 border-t border-[#2e2e2e] bg-[#171717] px-3 py-1.5 text-xs tabular-nums text-[#898989]">
            <span>{starts.length.toLocaleString()} {starts.length === 1 ? "line" : "lines"}</span>
            <span className="min-w-0 truncate">{language ? language.label + (!highlighted && !composing ? " · Plain text" : "") : "Plain text"}</span>
            <span className="shrink-0">Ln {position.line.toLocaleString()}, Col {position.column.toLocaleString()}</span>
        </footer>
    </>;
}

/**
 * Render a plain text file or a small safe Markdown subset.
 * @param {{fileId: string, kind: "text" | "markdown", navigate: Function}} props
 */
export default function FileContentPreview({fileId, fileName, kind, navigate, publicToken, onRegisterActions, resumeState, onResumeStateChange}) {
    const [content, setContent] = useState("");
    const [draft, setDraft] = useState("");
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [editing, setEditing] = useState(false);
    const [saving, setSaving] = useState(false);
    const [saveError, setSaveError] = useState("");
    const [saveMessage, setSaveMessage] = useState("");

    useEffect(() => {
        let cancelled = false;
        setContent("");
        setDraft("");
        setError("");
        setSaveError("");
        setSaveMessage("");
        setEditing(false);
        setLoading(true);

        (async () => {
            try {
                const streamUrl = await getPreviewUrl(fileId, publicToken);
                const response = await fetch(streamUrl);
                if (!response.ok) throw new Error(`Could not read this file (${response.status}).`);
                const value = await response.text();
                if (value.length > 5_000_000) throw new Error("This text file is larger than the 5 MB preview limit.");
                if (!cancelled) {
                    setContent(value);
                    setDraft(value);
                }
            } catch (err) {
                if (!cancelled) {
                    const message = err instanceof Error ? err.message : "Could not read this file.";
                    setError(message);
                    if (message.includes("session has expired")) navigate("/");
                }
            } finally {
                if (!cancelled) setLoading(false);
            }
        })();

        return () => {
            cancelled = true;
        };
    }, [fileId, kind, navigate, publicToken]);

    const canEdit = Boolean(fileId && !publicToken);

    const beginEditing = useCallback(() => {
        setDraft(content);
        setSaveError("");
        setSaveMessage("");
        setEditing(true);
    }, [content]);

    const cancelEditing = useCallback(() => {
        setDraft(content);
        setSaveError("");
        setEditing(false);
    }, [content]);

    const saveContent = useCallback(async () => {
        if (!canEdit || saving) return;
        const sessionToken = localStorage.getItem("token");
        if (!sessionToken) {
            setSaveError("Sign in again to save this file.");
            navigate("/");
            return;
        }

        if (new TextEncoder().encode(draft).byteLength > 5_000_000) {
            setSaveError("The edited file exceeds the 5 MB limit.");
            return;
        }

        setSaving(true);
        setSaveError("");
        setSaveMessage("");

        try {
            const response = await fetch(`${API_URL}/auth/file/${encodeURIComponent(fileId)}/content`, {
                method: "PUT",
                headers: {
                    Authorization: `Bearer ${sessionToken}`,
                    "Content-Type": "text/plain; charset=utf-8",
                },
                body: draft,
            });
            const data = await response.json().catch(() => ({}));

            if (response.status === 401) {
                if (localStorage.getItem("token") === sessionToken) {
                    endAuthSession(sessionToken);
                    navigate("/");
                }
                throw new Error("Your session has expired. Sign in again to save this file.");
            }
            if (!response.ok) throw new Error(data.detail || "Could not save this file.");

            setContent(draft);
            setEditing(false);
            setSaveMessage("Saved · storage links updated");
        } catch (err) {
            setSaveError(err instanceof Error ? err.message : "Could not save this file.");
        } finally {
            setSaving(false);
        }
    }, [canEdit, draft, fileId, navigate, saving]);

    useEffect(() => {
        onRegisterActions?.({
            canEdit: Boolean(canEdit && !loading && !error),
            editing,
            saving,
            saveError,
            onEdit: beginEditing,
            onCancel: cancelEditing,
            onSave: saveContent,
        });
    }, [onRegisterActions, canEdit, editing, saving, saveError, loading, error, beginEditing, cancelEditing, saveContent]);

    useEffect(() => () => onRegisterActions?.(null), [onRegisterActions]);

    if (loading) return <PreviewMessage message="Loading file…"/>;
    if (error) return <PreviewMessage message={error}/>;

    return <div className="flex h-full min-h-0 w-full flex-col bg-[#111111]">
        <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[#2e2e2e] bg-[#171717] px-4 py-2.5">
            <div className="min-w-0 text-xs text-[#898989]">
                <span>{editing ? "Editing source" : kind === "markdown" ? "Markdown preview" : "Plain text preview"}</span>
                <span className="ml-3">{(editing ? draft : content).length.toLocaleString()} characters</span>
            </div>
            {saveMessage && !editing && <span role="status" className="text-xs text-[#7ed6a8]">{saveMessage}</span>}
        </header>

        {editing ? <SourceEditor key="edit" fileName={fileName} value={draft} onChange={setDraft}/> : kind === "text" ? <SourceEditor key="preview" fileName={fileName} value={content} readOnly resumeKey={fileId} resumeState={resumeState} onResumeStateChange={onResumeStateChange}/> : <div className="min-h-0 w-full flex-1 overflow-hidden">
            <MarkdownPreview content={content} resumeState={resumeState} onResumeStateChange={onResumeStateChange}/>
        </div>}
    </div>;
}

/**
 * Render common Markdown blocks without injecting HTML from the uploaded file.
 * @param {{content: string}} props
 */
function MarkdownPreview({content, resumeState, onResumeStateChange}) {
    const lines = content.split(/\r?\n/);
    const blocks = [];
    let index = 0;
    const inline = (value) => value.split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|__[^_]+__|_[^_]+_|\[[^\]]+\]\([^)]+\))/g).map((part, i) => {
        if (part.startsWith("`") && part.endsWith("`")) return <code key={i}
                                                                     className="rounded bg-[#252525] px-1.5 py-0.5 font-mono text-[#a7e3c6]">{part.slice(1, -1)}</code>;
        if ((part.startsWith("**") && part.endsWith("**")) || (part.startsWith("__") && part.endsWith("__"))) return <strong
            key={i}>{part.slice(2, -2)}</strong>;
        if ((part.startsWith("*") && part.endsWith("*")) || (part.startsWith("_") && part.endsWith("_"))) return <em key={i}>{part.slice(1, -1)}</em>;
        const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
        if (link) return <a key={i} href={link[2]} target="_blank" rel="noreferrer"
                            className="text-[#3ecf8e] underline underline-offset-2">{link[1]}</a>;
        return part;
    });

    while (index < lines.length) {
        const line = lines[index];
        if (!line.trim()) {
            index++;
            continue;
        }
        if (line.startsWith("```") || line.startsWith("~~~")) {
            const marker = line.slice(0, 3);
            const code = [];
            index++;
            while (index < lines.length && !lines[index].startsWith(marker)) code.push(lines[index++]);
            if (index < lines.length) index++;
            blocks.push(<pre key={`code-${index}`}
                             className="overflow-x-auto rounded-lg border border-[#2e2e2e] bg-[#111111] p-4 text-sm leading-6"><code>{code.join("\n")}</code></pre>);
            continue;
        }
        const heading = line.match(/^(#{1,6})\s+(.+)$/);
        if (heading) {
            const level = heading[1].length;
            const sizes = ["", "text-3xl", "text-2xl", "text-xl", "text-lg", "text-base", "text-sm"];
            blocks.push(<h2 key={`heading-${index}`} className={`${sizes[level]} font-semibold text-[#f5f5f5]`}>{inline(heading[2])}</h2>);
            index++;
            continue;
        }
        if (/^\s*(---+|___+|\*\*\*+)\s*$/.test(line)) {
            blocks.push(<hr key={`rule-${index}`} className="border-[#3a3a3a]"/>);
            index++;
            continue;
        }
        if (/^\s*>\s?/.test(line)) {
            const quote = [];
            while (index < lines.length && /^\s*>\s?/.test(lines[index])) quote.push(lines[index++].replace(/^\s*>\s?/, ""));
            blocks.push(<blockquote key={`quote-${index}`} className="border-l-2 border-[#3ecf8e] pl-4 text-[#bdbdbd]">{quote.map((item, i) => <p
                key={i}>{inline(item)}</p>)}</blockquote>);
            continue;
        }
        const firstList = line.match(/^\s*([-*+]|\d+\.)\s+(.*)$/);
        if (firstList) {
            const ordered = /^\d/.test(firstList[1]);
            const items = [];
            while (index < lines.length) {
                const match = lines[index].match(/^\s*([-*+]|\d+\.)\s+(.*)$/);
                if (!match || /^\d/.test(match[1]) !== ordered) break;
                items.push(match[2]);
                index++;
            }
            const List = ordered ? "ol" : "ul";
            blocks.push(<List key={`list-${index}`} className={`${ordered ? "list-decimal" : "list-disc"} pl-6`}>{items.map((item, i) => <li
                key={i}>{inline(item)}</li>)}</List>);
            continue;
        }
        const paragraph = [line];
        index++;
        while (index < lines.length && lines[index].trim() && !/^(#{1,6})\s/.test(lines[index]) && !lines[index].startsWith("```") && !lines[index].startsWith("~~~") && !/^\s*(>|[-*+]|\d+\.)\s/.test(lines[index])) paragraph.push(lines[index++]);
        blocks.push(<p key={`paragraph-${index}`} className="leading-7 text-[#d4d4d4]">{paragraph.map((part, i) => <span key={i}>{i > 0 &&
            <br/>}{inline(part)}</span>)}</p>);
    }

    const articleRef = useRef(null);
    const resumeRestoringRef = useRef(false);
    useLayoutEffect(() => {
        const article = articleRef.current;
        if (!article) return;
        resumeRestoringRef.current = true;
        const maximum = Math.max(0, article.scrollHeight - article.clientHeight);
        article.scrollTop = resumeState?.kind === "markdown"
            ? maximum * Math.max(0, Math.min(1, Number(resumeState.scroll_ratio) || 0))
            : 0;
        const frame = window.requestAnimationFrame(() => {
            resumeRestoringRef.current = false;
            if (onResumeStateChange) {
                const available = Math.max(0, article.scrollHeight - article.clientHeight);
                onResumeStateChange({kind:"markdown", scroll_ratio:available > 0 ? Math.max(0, Math.min(1, article.scrollTop / available)) : 0});
            }
        });
        return () => window.cancelAnimationFrame(frame);
    }, [content, onResumeStateChange, resumeState]);

    return <article
        ref={articleRef}
        tabIndex={0}
        aria-label="Markdown file contents"
        onScroll={event => {
            const article = event.currentTarget;
            if (resumeRestoringRef.current || !onResumeStateChange) return;
            const maximum = Math.max(0, article.scrollHeight - article.clientHeight);
            onResumeStateChange({kind:"markdown", scroll_ratio:maximum>0?Math.max(0,Math.min(1,article.scrollTop/maximum)):0});
        }}
        onKeyDown={selectAllPreviewContent}
        className="h-full min-h-0 w-full overflow-y-auto overflow-x-auto overscroll-contain bg-[#151515] px-5 py-8 outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[#3ecf8e]/40 sm:px-10"
        style={{WebkitOverflowScrolling: "touch", scrollbarGutter: "stable"}}
    >
        <div
            className="mx-auto flex min-h-full w-full max-w-4xl flex-col gap-4 rounded-xl border border-[#2e2e2e] bg-[#1b1b1b] p-5 sm:p-8">{blocks}</div>
    </article>;
}

