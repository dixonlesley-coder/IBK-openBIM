// Option B — Compact Left-Edge Floor Stack + Flyout Popover.
// Click-only open (never accidental hover popups while panning near the edge).
// Selecting a sheet auto-closes the flyout and resets to Fit-to-View (via goToSheet).
import React, { useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "../brand/icons.jsx";
import { GEN_GROUPS, buildFloorNavModel } from "../lib/sheetFloorNav.js";
import { tx } from "../i18n/index.js";
import "../styles/sheetFloorNav.css";

const stopEvt = (e) => {
  e.stopPropagation();
};

export default function SheetFloorNav({
  sheetEntries = [],
  indexedByKey = {},
  shapes = [],
  activeKey = "",
  openGroupKeys = [],
  onSelectSheet,
  onSplitSheet,
  isSuggestion,
}) {
  const wrapRef = useRef(null);
  const [openFloorId, setOpenFloorId] = useState(null);
  const [discFilter, setDiscFilter] = useState("all");
  const [query, setQuery] = useState("");

  const model = useMemo(
    () => buildFloorNavModel({ sheetEntries, indexedByKey, shapes, activeKey, isSuggestion }),
    [sheetEntries, indexedByKey, shapes, activeKey, isSuggestion],
  );

  // Close on outside click or Escape while the flyout is open.
  useEffect(() => {
    if (!openFloorId) return undefined;
    const onDown = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) {
        setOpenFloorId(null);
        setQuery("");
      }
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.stopImmediatePropagation();
        e.preventDefault();
        setOpenFloorId(null);
        setQuery("");
      }
    };
    document.addEventListener("pointerdown", onDown, true);
    window.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onDown, true);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [openFloorId]);

  const openFloor = openFloorId ? model.floors.find((f) => f.id === openFloorId) || null : null;
  const openSet = useMemo(() => new Set(openGroupKeys || []), [openGroupKeys]);

  const filteredSheets = useMemo(() => {
    if (!openFloor) return [];
    const q = query.trim().toLowerCase();
    return openFloor.sheets.filter((s) => {
      if (discFilter !== "all" && s.discipline !== discFilter) return false;
      if (q && !`${s.number} ${s.title} ${s.full} ${s.discMeta.label}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [openFloor, discFilter, query]);

  if (!model.floors.length) return null;

  const toggleFloor = (id) => {
    setQuery("");
    setOpenFloorId((cur) => (cur === id ? null : id));
  };

  const handleSelect = (key) => {
    setOpenFloorId(null);
    setQuery("");
    onSelectSheet?.(key);
  };

  const handleSplit = (e, key) => {
    e.stopPropagation();
    setOpenFloorId(null);
    setQuery("");
    onSplitSheet?.(key);
  };

  const renderRow = (s) => {
    const isActive = s.key === activeKey || openSet.has(s.key);
    const displayNum = s.number || s.key.split("#").pop();
    const displayTitle = s.number ? s.title : s.full;
    return (
      <div
        key={s.key}
        role="button"
        tabIndex={0}
        className={`cv-flyout-row${isActive ? " is-active" : ""}`}
        onClick={() => handleSelect(s.key)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            handleSelect(s.key);
          }
        }}
        title={`${s.discMeta.label} · ${s.full}`}
      >
        <span className="cv-flyout-dot" style={{ background: s.discMeta.color }} aria-hidden="true" />
        <span className="cv-flyout-num">{displayNum}</span>
        <span className="cv-flyout-label">{displayTitle}</span>
        <span className="cv-flyout-badges">
          {s.suggestedCount > 0 && (
            <span className="cv-flyout-sug" title={tx("{{count}} pending suggestions", { count: s.suggestedCount })}>
              {s.suggestedCount}
            </span>
          )}
          {s.keptCount > 0 && (
            <span className="cv-flyout-kept" title={tx("{{count}} kept takeoff shape(s)", { count: s.keptCount })} />
          )}
          {onSplitSheet && s.key !== activeKey && (
            <button
              type="button"
              className="cv-flyout-split"
              aria-label={tx("Open side-by-side")}
              title={tx("Open side-by-side")}
              onClick={(e) => handleSplit(e, s.key)}
            >
              <Icon name="sideBySide" size={13} />
            </button>
          )}
        </span>
      </div>
    );
  };

  return (
    <div
      ref={wrapRef}
      className="cv-floor-nav"
      aria-label={tx("Floor and discipline sheet navigator")}
      onPointerDown={stopEvt}
      onDoubleClick={stopEvt}
      onWheel={stopEvt}
    >
      <div className="cv-floor-pill">
        <span className="cv-floor-hdr">{tx("Floor")}</span>
        {model.floors.map((fl) => {
          const matchingCount = discFilter === "all"
            ? fl.sheets.length
            : fl.sheets.filter((s) => s.discipline === discFilter).length;
          const isActive = fl.id === model.activeFloorId && !openFloorId;
          const isOpen = fl.id === openFloorId;
          return (
            <button
              key={fl.id}
              type="button"
              className={`cv-floor-btn${isActive ? " is-active" : ""}${isOpen ? " is-open" : ""}${matchingCount === 0 ? " is-empty" : ""}${fl.suggestedCount > 0 ? " has-sug" : ""}`}
              aria-expanded={isOpen}
              title={`${fl.name} (${matchingCount})`}
              onClick={() => toggleFloor(fl.id)}
            >
              {fl.code}
            </button>
          );
        })}

        {model.disciplines.length > 1 && (
          <>
            <span className="cv-floor-sep" aria-hidden="true" />
            <button
              type="button"
              className={`cv-disc-btn${discFilter === "all" ? " is-active" : ""}`}
              aria-pressed={discFilter === "all"}
              title={tx("All disciplines")}
              onClick={() => setDiscFilter("all")}
            >
              {tx("All")}
            </button>
            {model.disciplines.map((d) => (
              <button
                key={d.id}
                type="button"
                className={`cv-disc-btn${discFilter === d.id ? " is-active" : ""}`}
                aria-pressed={discFilter === d.id}
                title={d.label}
                onClick={() => setDiscFilter((cur) => (cur === d.id ? "all" : d.id))}
              >
                {d.code}
              </button>
            ))}
          </>
        )}
      </div>

      {openFloor && (
        <div className="cv-floor-flyout" role="dialog" aria-label={openFloor.name}>
          <div className="cv-flyout-head">
            <div style={{ minWidth: 0 }}>
              <span className="cv-flyout-title">{openFloor.name}</span>
              <span className="cv-flyout-count">
                {filteredSheets.length} {filteredSheets.length === 1 ? tx("sheet") : tx("sheets")}
              </span>
            </div>
            <button
              type="button"
              className="cv-flyout-close"
              aria-label={tx("Close")}
              onClick={() => { setOpenFloorId(null); setQuery(""); }}
            >
              <Icon name="close" size={14} />
            </button>
          </div>

          <div className="cv-flyout-search">
            <Icon name="search" size={13} />
            <input
              type="text"
              autoFocus
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={tx("Filter sheets…")}
              aria-label={tx("Filter sheets")}
            />
          </div>

          <div className="cv-flyout-list">
            {filteredSheets.length === 0 ? (
              <div className="cv-flyout-empty">
                <div>{tx("No matching sheets on this floor.")}</div>
                {discFilter !== "all" && (
                  <button type="button" onClick={() => setDiscFilter("all")}>
                    {tx("Show all disciplines")}
                  </button>
                )}
              </div>
            ) : openFloor.id === "GEN" ? (
              GEN_GROUPS.map((g) => {
                const items = filteredSheets.filter((s) => (s.genGroup || "details") === g.id);
                if (!items.length) return null;
                return (
                  <React.Fragment key={g.id}>
                    <div className="cv-flyout-group-hdr">{tx(g.label)}</div>
                    {items.map(renderRow)}
                  </React.Fragment>
                );
              })
            ) : (
              filteredSheets.map(renderRow)
            )}
          </div>
        </div>
      )}
    </div>
  );
}
