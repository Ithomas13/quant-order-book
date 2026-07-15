const fmtInt = (n) => Number(n).toLocaleString();
const fmtNum = (n, d = 1) => Number(n).toFixed(d);
const fmtCompact = (n) => {
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(n);
};

async function getJSON(url, opts) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "html") node.innerHTML = v;
    else node.setAttribute(k, v);
  }
  for (const c of children) node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  return node;
}

// ---------- Overview stat tiles ----------
function renderOverview(summary) {
  const tiles = [
    {
      label: "Engine correctness",
      value: `${summary.correctness.checks_passed}/${summary.correctness.checks_total}`,
      sub: "hand-worked test cases",
    },
    {
      // A gain RATIO got murky once the second (map-pool) optimization pass
      // shrank the gap between naive and pooled by speeding up both arms —
      // see bench/results/summary.md's honest caveat. Showing peak absolute
      // throughput instead avoids implying a clean ratio that no longer
      // holds, without hiding the underlying (still real) improvement.
      label: "Peak engine throughput",
      value: `${fmtCompact(summary.allocator_benchmark.throughput_ops_per_sec.pooled[1])} ops/sec`,
      sub: `pooled allocator, 5M-order synthetic benchmark — p99.9 tail: ` +
           `${summary.allocator_benchmark.p999_latency_ns.pooled.join("–")}ns`,
    },
    {
      label: "Real trades replayed (C++)",
      value: fmtCompact(summary.real_data_replay_cpp.events_replayed),
      sub: `${fmtCompact(summary.real_data_replay_cpp.throughput_orders_per_sec)} orders/sec`,
    },
    {
      label: "Agent research candidates",
      value: `${summary.agent_research_run.windows_tested}`,
      sub: `${summary.agent_research_run.promoted} promoted (guardrail rejected the rest — see below)`,
    },
    {
      label: "Signal hit rate (out-of-sample)",
      value: `${summary.agent_research_run.hit_rate_range_pct.join("–")}%`,
      sub: `EV/trade ≈ $${fmtNum(summary.agent_research_run.ev_per_trade_dollars_approx, 1)} after cost`,
    },
    {
      label: "LLM backend",
      value: "local Ollama",
      sub: summary.agent_research_run.llm_backend,
    },
  ];
  const grid = document.getElementById("overview-tiles");
  grid.innerHTML = "";
  for (const t of tiles) {
    grid.appendChild(el("div", { class: "stat-tile" }, [
      el("div", { class: "label" }, [t.label]),
      el("div", { class: "value" }, [t.value]),
      el("div", { class: "sub" }, [t.sub]),
    ]));
  }
}

// ---------- Guardrail funnel ----------
function renderFunnel(summary) {
  const r = summary.agent_research_run;
  const stages = [
    { label: "Windows tested", n: r.windows_tested, color: "var(--seq-250)" },
    { label: "Statistically significant", n: r.statistically_significant, color: "var(--seq-350)" },
    { label: "Economically significant", n: r.economically_significant, color: "var(--seq-450)" },
    { label: "Promoted (human-approved)", n: r.promoted, color: "var(--seq-550)" },
  ];
  const max = stages[0].n || 1;
  const wrap = document.getElementById("funnel");
  wrap.innerHTML = "";
  for (const s of stages) {
    const pct = Math.max((s.n / max) * 100, s.n > 0 ? 4 : 0);
    wrap.appendChild(el("div", { class: "funnel-row" }, [
      el("div", { class: "funnel-label" }, [s.label]),
      el("div", { class: "funnel-track" }, [
        el("div", { class: "funnel-fill", style: `width:${pct}%; background:${s.color}` }),
      ]),
      el("div", { class: "funnel-value" }, [fmtInt(s.n)]),
    ]));
  }
  wrap.appendChild(el("p", { style: "color:var(--text-muted); font-size:12.5px; margin:12px 0 0;" }, [
    "Every candidate cleared statistical significance; none survived the modeled 0.10%/side " +
    "taker-fee cost floor. See Honesty Notes below.",
  ]));
}

// ---------- Judge eval panel ----------
function renderEval(evalData) {
  const wrap = document.getElementById("eval-panel");
  wrap.innerHTML = "";
  const s = evalData.summary;
  if (!s) {
    wrap.appendChild(el("p", { class: "loading-text" }, ["No eval results committed yet."]));
    return;
  }
  const pct = Math.round((s.passed / s.total) * 100);
  wrap.appendChild(el("div", { class: "stat-tile", style: "margin-bottom:14px;" }, [
    el("div", { class: "label" }, ["Golden-case pass rate"]),
    el("div", { class: "value" }, [`${s.passed}/${s.total} (${pct}%)`]),
    el("div", { class: "sub" }, [`backend: ${s.backend}`]),
  ]));
  for (const c of evalData.cases) {
    const passed = c.passed;
    wrap.appendChild(el("div", { style: "margin-bottom:10px; font-size:13px;" }, [
      el("span", { class: `pill ${passed ? "good" : "critical"}`, style: "margin-right:8px;" }, [
        el("span", { class: "dot" }), passed ? "pass" : "fail",
      ]),
      el("span", { style: "color:var(--text-secondary);" }, [c.name]),
    ]));
  }
}

// ---------- Latency bar chart ----------
function renderLatencyChart(summary) {
  const nodes = [...summary.trace_summary.nodes].sort((a, b) => b.total_ms - a.total_ms);
  const max = Math.max(...nodes.map((n) => n.total_ms));
  const wrap = document.getElementById("latency-chart");
  wrap.innerHTML = "";
  for (const n of nodes) {
    const pct = Math.max((n.total_ms / max) * 100, 1);
    wrap.appendChild(el("div", { class: "bar-row" }, [
      el("div", { class: "name" }, [n.name]),
      el("div", { class: "bar-track" }, [el("div", { class: "bar-fill", style: `width:${pct}%` })]),
      el("div", { class: "val" }, [`${fmtNum(n.total_ms, 0)}ms`]),
    ]));
  }
}

// ---------- Research results table ----------
function renderResearchTable(log) {
  const tbody = document.querySelector("#research-table tbody");
  tbody.innerHTML = "";
  if (!log.records.length) {
    tbody.appendChild(el("tr", {}, [el("td", { colspan: "8", class: "loading-text" }, ["No research log committed yet."])]));
    return;
  }
  for (const r of log.records) {
    const hitRate = r.test?.hit_rate != null ? `${(r.test.hit_rate * 100).toFixed(2)}%` : "—";
    const ev = r.test_economics?.ev_per_trade_dollars != null
      ? `$${fmtNum(r.test_economics.ev_per_trade_dollars, 2)}` : "—";
    const pill = (ok) => el("span", { class: `pill ${ok ? "good" : "critical"}` }, [
      el("span", { class: "dot" }), ok ? "yes" : "no",
    ]);
    tbody.appendChild(el("tr", {}, [
      el("td", {}, [String(r.window)]),
      el("td", {}, [fmtInt(r.test?.n ?? 0)]),
      el("td", {}, [hitRate]),
      el("td", {}, [ev]),
      el("td", {}, [pill(r.statistically_significant)]),
      el("td", {}, [pill(r.economically_significant)]),
      el("td", {}, [pill(r.promoted)]),
      el("td", { style: "color:var(--text-muted); font-size:12px;" }, [r.llm_judge_mode || "—"]),
    ]));
  }
}

// ---------- Live benchmark ----------
function renderLiveResult(data) {
  const wrap = document.getElementById("live-results");
  wrap.innerHTML = "";
  const naive = data.sections["NAIVE (HeapNodeAllocator: new/delete per order)"];
  const pooled = data.sections["OPTIMIZED (PoolNodeAllocator: preallocated arena free-list)"];
  if (!naive || !pooled) {
    wrap.appendChild(el("p", { class: "error-text" }, ["Unexpected benchmark output format."]));
    return;
  }
  const naiveThroughput = parseFloat(naive["throughput"]);
  const pooledThroughput = parseFloat(pooled["throughput"]);
  const speedup = (pooledThroughput / naiveThroughput).toFixed(2);

  const tile = (label, value, sub) => el("div", { class: "stat-tile" }, [
    el("div", { class: "label" }, [label]),
    el("div", { class: "value" }, [value]),
    el("div", { class: "sub" }, [sub || ""]),
  ]);

  wrap.appendChild(tile("Naive throughput", fmtCompact(naiveThroughput) + " ops/sec", naive["latency mean"] + " mean latency"));
  wrap.appendChild(tile("Pooled throughput", fmtCompact(pooledThroughput) + " ops/sec", pooled["latency mean"] + " mean latency"));
  wrap.appendChild(tile("Speedup, this run", `${speedup}×`, `n=${fmtInt(data.n)} orders, just executed`));
  wrap.appendChild(tile("p99.9 tail", `${naive["latency p99.9"]} → ${pooled["latency p99.9"]}`, "naive → pooled, this run"));
}

async function runLiveBenchmark() {
  const btn = document.getElementById("run-btn");
  const n = document.getElementById("n-input").value;
  btn.disabled = true;
  const originalText = btn.textContent;
  btn.innerHTML = '<span class="spinner"></span>Running…';
  try {
    const data = await getJSON(`/api/run-benchmark?n=${encodeURIComponent(n)}`, { method: "POST" });
    renderLiveResult(data);
  } catch (e) {
    document.getElementById("live-results").innerHTML = "";
    document.getElementById("live-results").appendChild(el("p", { class: "error-text" }, [String(e.message || e)]));
  } finally {
    btn.disabled = false;
    btn.textContent = originalText;
  }
}

// ---------- Boot ----------
async function main() {
  try {
    const [summary, log, evalData] = await Promise.all([
      getJSON("/api/summary"),
      getJSON("/api/research-log"),
      getJSON("/api/eval"),
    ]);
    renderOverview(summary);
    renderFunnel(summary);
    renderEval(evalData);
    renderLatencyChart(summary);
    renderResearchTable(log);
  } catch (e) {
    document.getElementById("overview-tiles").innerHTML = "";
    document.getElementById("overview-tiles").appendChild(
      el("p", { class: "error-text" }, [`Failed to load dashboard data: ${e.message}`])
    );
  }
}

document.getElementById("run-btn").addEventListener("click", runLiveBenchmark);
main();
