# F0g — "Chat with Notebook" panel expandable

goal: notebook chat panel gets an expand/collapse toggle that makes the chat fill the browser window and puts it back, without losing chat state.

## Findings (read-only)
- Page `frontend/src/app/(dashboard)/notebooks/[id]/page.tsx`: desktop = 3 columns (sources 1/3, notes 1/3, chat `flex-1`). Mobile = tabs. `ChatColumn` is rendered in one wrapper per layout (mobile only when `!isDesktop`).
- `ChatColumn.tsx` holds `useNotebookChat` (messages, streaming state). **Remounting it loses in-flight stream + local messages** → expand must NOT move it in the React tree (no portal, no second instance, no conditional render). Toggle CSS on the existing wrapper only.
- `ChatPanel.tsx` (shared with source chat `sources/[id]/page.tsx`) header = title + Sessions button. No expand control.
- `AppShell` = `flex h-screen overflow-hidden`; no transform/filter ancestors → `position: fixed` child works (escapes overflow).
- Radix Dialog overlay/content = `z-50` → overlay at `z-40` keeps session/reference dialogs above it.
- Existing collapse state store `lib/stores/notebook-columns-store.ts` (persisted). Expand is NOT persisted (open notebook = normal layout always) → plain `useState` in page.
- No lib needed (lucide-react `Maximize2`/`Minimize2` already dep).

Chosen: fullscreen toggle (fixed overlay), not drag-resize. Simpler, works desktop + mobile, no new dep. Drag-resize = out of scope.

## Steps
1. `frontend/src/components/sources/ChatPanel.tsx`
   - props: `isExpanded?: boolean`, `onToggleExpand?: () => void`.
   - header right side: wrap Sessions dialog + new button in `<div className="flex items-center gap-1">`. Button only when `onToggleExpand` given: `variant="ghost" size="sm"`, icon `isExpanded ? Minimize2 : Maximize2` (h-4 w-4), `aria-label` + `title` = `isExpanded ? t('chat.collapseChat') : t('chat.expandChat')`, `aria-pressed={!!isExpanded}`, `data-testid="chat-expand-toggle"`.
   - Source chat page passes nothing → no button there (no behavior change).
2. `frontend/src/app/(dashboard)/notebooks/components/ChatColumn.tsx`: add optional props `isExpanded?`, `onToggleExpand?`; pass through to `ChatPanel`.
3. `frontend/src/app/(dashboard)/notebooks/[id]/page.tsx`
   - `const [chatExpanded, setChatExpanded] = useState(false)`.
   - const `expandedChatClass = 'fixed inset-0 z-40 bg-background p-4 sm:p-6 flex flex-col'`.
   - desktop chat wrapper: `cn('transition-all duration-150 flex-1 min-w-0 lg:pr-6 lg:-mr-6', chatExpanded && expandedChatClass)` (when expanded, drop `lg:pr-6 lg:-mr-6` → use `cn` so `fixed` wins; executioner verify classes don't fight, e.g. put base classes in `!chatExpanded &&` branch).
   - mobile: same `fixed` class on a wrapper div around the mobile `<ChatColumn>` (wrapper `className={cn('h-full', chatExpanded && expandedChatClass)}`).
   - pass `isExpanded={chatExpanded}` + `onToggleExpand={() => setChatExpanded(v => !v)}` to both `ChatColumn`s.
   - `useEffect` while `chatExpanded`: `keydown` listener on `window` → `Escape` and NOT `(e.target as Element)?.closest?.('[role="dialog"]')` and NOT `e.defaultPrevented` → `setChatExpanded(false)`. Cleanup on unmount/collapse. (Esc inside a Radix dialog closes only the dialog.)
   - Same element stays mounted in both states (only className changes) → chat state + stream survive toggle.
   - `ChatPanel` Card is `h-full flex-1` → fills overlay; ScrollArea + composer already flex-fill.
4. i18n: `frontend/src/lib/locales/*/index.ts` (all 16: bn-IN ca-ES de-DE en-US es-ES fr-FR it-IT ja-JP pl-PL pt-BR ru-RU tr-TR zh-CN zh-TW) add under `chat:` → `expandChat: "Expand chat"`, `collapseChat: "Exit full screen"` (translate where easy, else English). `locales/index.test.ts` must pass (shape check).
5. Tests (vitest, colocated):
   - `frontend/src/components/sources/ChatPanel.test.tsx`: (a) no `onToggleExpand` → no `chat-expand-toggle`; (b) with it → button rendered, click calls handler once; `isExpanded` true → aria-label = collapse text, `aria-pressed="true"`.
   - `frontend/src/app/(dashboard)/notebooks/components/ChatColumn.test.tsx`: ChatPanel mock receives `isExpanded`/`onToggleExpand` (mock as `vi.fn` component, assert props).
6. `e2e/test_f0g_chat_expand_ui.py` (new, playwright headless chrome, style of `e2e/test_f0f_chat_stream_ui.py`, viewport 1440x900 + one 390x844 case): see checks 5-9. Read-only on existing notebook `notebook:xjbd3y66892e47ubv4yn`; do not send messages (no LLM need) except check 8 (optional, 1 short message, scratch session deleted after).
7. `CHANGELOG.md` `## [Unreleased]` → existing `### Added` section if present else create once (currently only `### Changed` exists → add `### Added` once): "Notebook chat can be expanded to fill the window (button in the chat header; Esc or the button restores the layout)."
8. Docs: one line in user guide where notebook chat panel is described (grep `docs/3-USER-GUIDE` for "Chat with Notebook"/chat panel; if no fitting spot, skip). No ADR (small UI change).

## Deps
none new. `lucide-react` (ISC, already dep).

## Resources
Frontend only. 0 VRAM, 0 extra RAM. No LLM needed for checks 1-7, 9.

## Checks
1. `cd frontend && npm run lint` → 0 errors.
2. `cd frontend && npm run test` → all pass, incl. new ChatPanel expand tests + `locales/index.test.ts`.
3. `cd frontend && npm run build` → ok.
4. `grep -c "expandChat" frontend/src/lib/locales/*/index.ts` → each file 1 (16 files).
5. UI desktop 1440x900, open `http://localhost:3000/notebooks/notebook%3Axjbd3y66892e47ubv4yn`: chat header shows `[data-testid=chat-expand-toggle]` with aria-label "Expand chat"; sources + notes columns visible.
6. Click toggle → chat card bounding box ≥ 95% of viewport width and height (covers sidebar + sources + notes columns); sidebar/Sources column not clickable (elementFromPoint at their old center hits the chat overlay); toggle aria-label "Exit full screen", `aria-pressed=true`; messages area + composer textarea visible and typeable.
7. Click toggle again → layout back: chat width ≈ same as step 5 (±5 px), sources + notes visible. Expand again → press `Escape` → layout back.
8. State survives: expanded, open Sessions dialog → dialog visible above chat (not hidden behind overlay); press Escape → dialog closes, chat STILL expanded. Type text in composer, toggle collapse → text still in composer (same instance, no remount). (Optional, LLM up: send 1 short message, toggle mid-stream → answer keeps streaming and completes in the bubble.)
9. Mobile 390x844: Chat tab → toggle visible; click → chat fills viewport (tabs + notebook header hidden behind); click → back to tabbed view, Chat tab still active.
10. Source chat page `/sources/<id>`: no expand toggle rendered (unchanged).
11. Both themes: toggle with dark mode → overlay background = theme background (no transparent see-through).
12. Browser console: no new errors/warnings during checks 5-9.

## Risks
- `fixed` inside a future ancestor with `transform`/`filter`/`will-change` would trap the overlay in that box. Today none; check 6 catches regression.
- z-index: overlay z-40 must stay under Radix dialogs (z-50) and toasts; above sidebar (check sidebar has no z ≥ 40; none found).
- Esc handler vs. dialogs: guarded by `closest('[role="dialog"]')` + `defaultPrevented`; check 8.
- Class conflicts (`lg:-mr-6`, `basis`, `min-w-0`) when expanded → toggle base classes off when expanded, don't stack.
- Desktop branch stays in DOM on mobile (`hidden lg:flex`); its wrapper with `fixed` is still inside `hidden` parent → invisible, fine. But mobile path renders a 2nd ChatColumn only when `!isDesktop` — unchanged behavior.
