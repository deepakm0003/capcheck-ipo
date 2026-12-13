import * as pdfjs from "pdfjs-dist";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useEffect, useRef, useState } from "react";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

// One loaded copy per document for the whole session; RHPs run to hundreds of pages.
const loaded = new Map<string, Promise<PDFDocumentProxy>>();

function load(documentId: string): Promise<PDFDocumentProxy> {
  let p = loaded.get(documentId);
  if (!p) {
    // The API serves only the sanitised copy. Scripts in the PDF are never run, and pdf.js may not use
    // eval for fonts (defence against font-based code execution such as CVE-2024-4367).
    p = pdfjs.getDocument({ url: `/api/documents/${documentId}/file`, withCredentials: true,
      enableScripting: false, isEvalSupported: false } as Parameters<typeof pdfjs.getDocument>[0]).promise;
    p.catch(() => loaded.delete(documentId));
    loaded.set(documentId, p);
  }
  return p;
}

interface Props {
  documentId: string;
  fileName: string;
  page: number; // physical page, 1-based
  bbox: [number, number, number, number] | null; // PDF points, origin top-left (PyMuPDF)
  onPage: (page: number) => void;
}

export function PdfViewer({ documentId, fileName, page, bbox, onPage }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [width, setWidth] = useState(0);
  const [scale, setScale] = useState(1);
  const [fit, setFit] = useState(1); // scale at which the page fills the pane's width
  const [zoom, setZoom] = useState<number | null>(null); // null: automatic
  const [pageInput, setPageInput] = useState(String(page));

  useEffect(() => setPageInput(String(page)), [page]);
  // Each new value starts at the automatic zoom again.
  useEffect(() => setZoom(null), [documentId, page, bbox?.[0], bbox?.[1]]);

  useEffect(() => {
    let live = true;
    setDoc(null);
    setError(null);
    load(documentId).then((d) => live && setDoc(d), (e) => live && setError(String(e?.message ?? e)));
    return () => { live = false; };
  }, [documentId]);

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    if (!doc || !width || !canvas.current) return;
    let task: RenderTask | null = null;
    let live = true;
    doc.getPage(Math.min(Math.max(page, 1), doc.numPages)).then((p) => {
      if (!live || !canvas.current) return;
      const base = p.getViewport({ scale: 1 });
      const fitScale = (width - 2) / base.width;
      // Automatic: enlarge small print (a newspaper-size price band ad) until the cited
      // figure is about 16 px tall on screen, up to 4x the fitted size.
      const auto = bbox ? Math.min(Math.max(16 / ((bbox[3] - bbox[1]) * fitScale), 1), 4) : 1;
      const s = fitScale * (zoom ?? auto);
      setFit(fitScale);
      const viewport = p.getViewport({ scale: s });
      const dpr = window.devicePixelRatio || 1;
      const c = canvas.current;
      c.width = Math.floor(viewport.width * dpr);
      c.height = Math.floor(viewport.height * dpr);
      c.style.width = `${Math.floor(viewport.width)}px`;
      c.style.height = `${Math.floor(viewport.height)}px`;
      setScale(s);
      task = p.render({ canvas: c, viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined });
      task.promise.then(() => {
        // Scroll only the page pane (not the window) so the highlighted value sits mid-view. An instant jump
        // after the next frame: a smooth scroll could be cut short by layout still settling, leaving the top
        // of the page in view and the value off-screen.
        requestAnimationFrame(() => {
          const pane = wrap.current;
          const b = box.current;
          if (!live || !pane || !b) return;
          pane.scrollTop = b.offsetTop + b.offsetHeight / 2 - pane.clientHeight / 2;
          pane.scrollLeft = b.offsetLeft + b.offsetWidth / 2 - pane.clientWidth / 2;
        });
      }, () => undefined);
    });
    return () => { live = false; task?.cancel(); };
  }, [doc, page, width, zoom, bbox]);

  const go = (n: number) => doc && onPage(Math.min(Math.max(n, 1), doc.numPages));
  const factor = scale / fit;
  const zoomTo = (z: number) => setZoom(Math.min(Math.max(Math.round(z * 4) / 4, 0.5), 6));
  const pad = 3;

  return (
    <div className="viewer">
      <div className="viewer-bar small">
        <span className="muted" title={fileName}>{fileName}</span>
        <span className="spacer" />
        <button className="btn small" onClick={() => zoomTo(factor - 0.25)} aria-label="Zoom out">−</button>
        <span className="muted num" style={{ minWidth: 40, textAlign: "center" }}>{Math.round(factor * 100)}%</span>
        <button className="btn small" onClick={() => zoomTo(factor + 0.25)} aria-label="Zoom in">+</button>
        <button className="btn small" onClick={() => setZoom(1)}>Fit</button>
        <button className="btn small" onClick={() => go(page - 1)} disabled={!doc || page <= 1} aria-label="Previous page">←</button>
        <form onSubmit={(e) => { e.preventDefault(); go(Number(pageInput) || page); }}>
          <input aria-label="Page" className="num" value={pageInput} onChange={(e) => setPageInput(e.target.value)}
            style={{ width: 56, padding: "3px 6px", textAlign: "center" }} />
        </form>
        <span className="muted num">of {doc?.numPages ?? "…"}</span>
        <button className="btn small" onClick={() => go(page + 1)} disabled={!doc || page >= doc.numPages} aria-label="Next page">→</button>
      </div>
      <div className="viewer-page" ref={wrap}>
        {error && <p className="error" style={{ padding: 16 }}>Couldn't open the document: {error}</p>}
        {!doc && !error && <p className="muted" style={{ padding: 16 }}>Opening the document…</p>}
        <div style={{ position: "relative", width: "fit-content" }}>
          <canvas ref={canvas} />
          {bbox && doc && (
            <div ref={box} className="hl-box" aria-label="Where this value was read" style={{
              left: bbox[0] * scale - pad, top: bbox[1] * scale - pad,
              width: (bbox[2] - bbox[0]) * scale + 2 * pad, height: (bbox[3] - bbox[1]) * scale + 2 * pad,
            }} />
          )}
        </div>
      </div>
    </div>
  );
}
