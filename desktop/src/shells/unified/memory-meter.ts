type MemoryDetails = { compactCount?: number; compactStatus?: string; recallSources?: string[]; compactBackground?: string; compactExperiment?: string };

/** Owns the composer gauge and its document-level dismissal listeners. */
export function mountMemoryMeter(tokenBar: HTMLElement, escapeHtml: (value:string) => string, syncComposerMetaVisibility: () => void) {
  let lastTokenUsage: number | undefined;
  let lastTokenLimit: number | undefined;
  let lastMemoryDetails: MemoryDetails = {};

  function closeMemoryPanel(event: PointerEvent | KeyboardEvent): void {
    const details = tokenBar.querySelector<HTMLDetailsElement>('details[open]');
    if (!details) return;
    if (event instanceof KeyboardEvent) {
      if (event.key !== 'Escape') return;
      event.stopPropagation();
      details.querySelector('summary')?.focus({ preventScroll: true });
    } else if (event.composedPath().includes(tokenBar)) return;
    details.open = false;
  }
  document.addEventListener('pointerdown', closeMemoryPanel, true);
  document.addEventListener('keydown', closeMemoryPanel, true);

  function updateTokenBar(
    usage: number | undefined, limit: number | undefined,
    details: MemoryDetails = lastMemoryDetails,
  ): void {
    // Ignore spurious zero from backend before deferred messages.jsonl is loaded.
    if (usage === 0 && lastTokenUsage !== undefined && lastTokenUsage > 0) usage = lastTokenUsage;
    if (usage !== undefined) lastTokenUsage = usage;
    if (limit !== undefined) lastTokenLimit = limit;
    const detailsWereOpen = tokenBar.querySelector<HTMLDetailsElement>(".unified-memory-details")?.open ?? false;
    lastMemoryDetails = {
      compactCount: details.compactCount !== undefined
        ? (Number.isSafeInteger(details.compactCount) && details.compactCount >= 0 ? details.compactCount : undefined)
        : lastMemoryDetails.compactCount,
      compactStatus: details.compactStatus !== undefined
        ? (typeof details.compactStatus === "string" ? details.compactStatus.trim().slice(0, 500) : undefined)
        : lastMemoryDetails.compactStatus,
      recallSources: details.recallSources !== undefined
        ? (Array.isArray(details.recallSources)
          ? details.recallSources.filter((item): item is string => typeof item === "string").slice(0, 20).map(item => item.slice(0, 200))
          : undefined)
        : lastMemoryDetails.recallSources,
      compactBackground: details.compactBackground !== undefined
        ? (typeof details.compactBackground === "string" ? details.compactBackground.trim().slice(0, 500) : undefined)
        : lastMemoryDetails.compactBackground,
      compactExperiment: details.compactExperiment !== undefined
        ? (typeof details.compactExperiment === "string" ? details.compactExperiment.trim().slice(0, 500) : undefined)
        : lastMemoryDetails.compactExperiment,
    };
    const hasUsage = usage !== undefined && limit !== undefined && Number.isFinite(usage) && Number.isFinite(limit) && limit > 0;
    if (!hasUsage && lastMemoryDetails.compactCount === undefined
        && !lastMemoryDetails.compactStatus && !lastMemoryDetails.recallSources?.length
        && !lastMemoryDetails.compactBackground && !lastMemoryDetails.compactExperiment) {
      tokenBar.classList.add("hidden");
      syncComposerMetaVisibility();
      return;
    }
    const ratio = hasUsage ? Math.max(0, usage! / limit!) : 0;
    let cls = "unified-token-bar";
    if (ratio >= 0.95) cls += " unified-token-red";
    else if (ratio >= 0.85) cls += " unified-token-yellow";
    tokenBar.className = cls;
    const percent = ratio * 100;
    const number = percent > 0 && percent < .1 ? '&lt;0.1' : String(Number(percent.toFixed(1)));
    const usageText = hasUsage ? `上下文 ${number}%` : '上下文用量暂不可用';
    const precise = hasUsage
      ? `${Math.round(usage!).toLocaleString('en-US')} / ${Math.round(limit!).toLocaleString('en-US')} tokens`
      : '用量暂不可用';
    const countText = lastMemoryDetails.compactCount === undefined ? '' : `<p>已压缩 ${lastMemoryDetails.compactCount} 次</p>`;
    const sourceText = lastMemoryDetails.recallSources?.length
      ? `<p>记忆来源：${lastMemoryDetails.recallSources.map(source => escapeHtml(source)).join("、")}</p>` : "";
    const compactText = lastMemoryDetails.compactStatus
      ? `<p>最近压缩：${escapeHtml(lastMemoryDetails.compactStatus)}</p>` : "";
    const backgroundText = lastMemoryDetails.compactBackground
      ? `<p>后台压缩：${escapeHtml(lastMemoryDetails.compactBackground)}</p>` : "";
    const experimentText = lastMemoryDetails.compactExperiment
      ? `<p>自动策略实验：${escapeHtml(lastMemoryDetails.compactExperiment)}</p>` : "";
    const focused = tokenBar.querySelector('summary:focus');
    const previousScroll = tokenBar.querySelector('.memory-panel')?.scrollTop ?? 0;
    tokenBar.innerHTML = `<details class="unified-memory-details"${detailsWereOpen ? " open" : ""}>
      <summary aria-label="${usageText}，查看记忆详情" title="${usageText} · 查看记忆详情"><span class="memory-ring" aria-hidden="true" style="--fill:${Math.min(100, percent)}%"></span>${hasUsage ? `<span class="meter-percent">${number}%</span>` : ''}</summary>
      <div class="memory-panel"><strong>上下文与记忆</strong><p class="memory-usage">${precise}</p>
        ${countText}${compactText}${backgroundText}${experimentText}${sourceText}
      </div></details>`;
    if (focused) tokenBar.querySelector('summary')?.focus({ preventScroll: true });
    const panel = tokenBar.querySelector('.memory-panel');
    if (panel && previousScroll) panel.scrollTop = previousScroll;
    syncComposerMetaVisibility();
  }

  return {
    update: updateTokenBar,
    refresh() { updateTokenBar(lastTokenUsage, lastTokenLimit); },
    dispose() {
      document.removeEventListener('pointerdown', closeMemoryPanel, true);
      document.removeEventListener('keydown', closeMemoryPanel, true);
    },
  };
}
