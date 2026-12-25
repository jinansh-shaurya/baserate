"use strict";
const app = document.getElementById("app");
const q = document.getElementById("q");
const chips = document.getElementById("chips");
const errorEl = document.getElementById("error");
let DATA = null;

function esc(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function fmt(n){return (n>0?"+":"")+Number(n).toFixed(1)+"%";}

function render(t){
  errorEl.textContent = "";
  const pills = t.ranges.map(r=>r.calibrated?`<div class="pill">${r.days} day${r.days>1?"s":""} ${Number(r.calibrated.typical).toFixed(1)}%<small>typical (median |move|, rolling 5y) · calibrated middle half ${fmt(r.calibrated.middleHalf[0])} to ${fmt(r.calibrated.middleHalf[1])} · calibrated 80% range ${fmt(r.calibrated.range80[0])} to ${fmt(r.calibrated.range80[1])} · backtest covered ${(r.calibrated.backtestCoverage80*100).toFixed(0)}% at nominal 80%</small></div>`:`<div class="pill">${r.days} day${r.days>1?"s":""} ${Number(r.typical).toFixed(1)}%<small>typical (median |move|) · middle half ${fmt(r.p25)} to ${fmt(r.p75)} · n=${r.n} overlapping windows</small></div>`).join("");
  const signals = t.signals.map((s,i)=>{const cite=s.edgarUrl?` · <a href="${esc(s.edgarUrl)}" target="_blank" rel="noopener">EDGAR filing</a>`:(s.citationNote?` · ${esc(s.citationNote)}`:"");
    return `<li>${esc(s.summary)} <button type="button" class="chip-cite" data-cite="${i}" aria-expanded="false" aria-controls="cite-${i}" aria-label="Show citation ${i+1}">[${i+1}]</button><div id="cite-${i}" hidden><blockquote>“${esc(s.quote)}”</blockquote><small>${esc(s.form||(t.filing?t.filing.type:"Filing"))} · ${esc(s.section)} · filed ${esc(s.filed||(t.filing?t.filing.filed:""))} · accession ${esc(s.accession||(t.filing?t.filing.accession:""))}${cite}</small></div></li>`;}).join("");
  const analogues = t.analogues.map(a=>`<article class="analogue"><strong>${esc(a.date)}</strong><p>${esc(a.label)}</p><p>Next 20 days: <strong>${fmt(a.outcome20)}</strong><br>Typical was ${Number(a.typical).toFixed(1)}%</p></article>`).join("");
  const methodBadge = t.sampleSignals ? '<span class="badge">Sample filing signals</span>'
    : t.extractionMethod === "mock_keyword_pilot" ? '<span class="badge">Real filing · mock extraction pilot (not Nebius)</span>'
    : t.extractionMethod === "mock_keyword_pipeline" ? '<span class="badge">Real filing · mock keyword pipeline (not Nebius)</span>'
    : t.extractionMethod ? `<span class="badge">Extraction: ${esc(t.extractionMethod)}</span>` : "";
  const filingNote = t.filing && t.filing.extractionNote ? `<p class="disclaimer">${esc(t.filing.extractionNote)}</p>` : "";
  const emptySignals = t.signals.length ? "" : `<p>${t.quarantined
    ? "Filing signals did not pass citation validation, so none are shown — base rates only for now."
    : `No filing signals extracted yet for ${esc(t.ticker)} — base rates only for now. Filing extraction is planned on Nebius AI Cloud.`}</p>`;
  const rows = t.ranges.map(r=>`<tr><td>${r.days}d</td><td>${Number(r.typical).toFixed(1)}%</td><td>${fmt(r.p25)}</td><td>${fmt(r.p75)}</td><td>${r.n} overlapping</td></tr>`).join("");
  app.innerHTML = `
  <section class="card"><h2>${esc(t.ticker)} — ${esc(t.name)} ${t.filing ? `<span class="badge">${esc(t.filing.badge)}</span>` : ""}</h2>
  <p>${esc(t.sector)} · Last close $${Number(t.lastClose).toFixed(2)} · as of ${esc(t.asOf||DATA.asOf||"")}</p>
  <p class="disclaimer">Base rates: ${esc(t.priceSource||DATA.priceSource||"source not labelled")} · ${esc(t.priceRowsUsed||"")} price rows, ${esc(t.priceFirstDate||"")} to ${esc(t.priceLastDate||"")}.</p>
  <p class="verdict">${esc(t.verdict)}</p><div class="pills">${pills}</div>
  <p class="disclaimer">${esc(DATA.calibrationNote||"")} ${esc(t.nDisclosure||"n counts overlapping windows, not independent observations.")} Ranges are not symmetric around zero.</p>
  <details><summary>Show the numbers</summary><table><caption class="sr-only">Historical move ranges by window</caption><thead><tr><th scope="col">Window</th><th scope="col">Typical</th><th scope="col">p25</th><th scope="col">p75</th><th scope="col">n (overlapping)</th></tr></thead><tbody>${rows}</tbody></table></details></section>
  <section class="card"><h3>Does the filing change that? ${methodBadge}</h3><p><span class="badge">${esc(t.filingVerdict)}</span></p>${filingNote}${t.signals.length && !t.widthTested?'<p class="disclaimer">Width effect untested: extracted signals alone do not prove wider/narrower moves until the analogue width test passes.</p>':""}${emptySignals}<ul>${signals}</ul></section>
  ${t.latest8k?`<section class="card"><h3>Latest 8-K — separate evidence tier <span class="badge">${esc(t.latest8k.filing.badge)} · Items ${esc((t.latest8k.filing.items||[]).join(", ")||"not listed")}</span> <span class="badge">Real filing · mock keyword 8-K + furnished exhibit extraction (not Nebius)</span></h3><p class="disclaimer">${esc(t.latest8k.filing.extractionNote)}</p>${t.latest8k.signals.length?`<ul>${t.latest8k.signals.map((s,i)=>`<li>${esc(s.summary)} <button type="button" class="chip-cite" data-cite8="${i}" aria-expanded="false" aria-controls="cite8-${i}" aria-label="Show 8-K citation ${i+1}">[8K-${i+1}]</button><div id="cite8-${i}" hidden><blockquote>“${esc(s.quote)}”</blockquote><small>8-K · ${esc(s.section)}${s.sourceDocument?` · ${esc(s.sourceDocument)}`:" · primary document"} · filed ${esc(s.filed)} · accession ${esc(s.accession)} · <a href="${esc(s.documentUrl||s.edgarUrl)}" target="_blank" rel="noopener">${s.sourceDocument?"EDGAR exhibit":"EDGAR filing"}</a></small></div></li>`).join("")}</ul>`:`<p>No mock 8-K signals passed the keyword/citation gate for this filing (primary document plus furnished Item 2.02/7.01 exhibits where present) — the 8-K above is metadata-only evidence for now.</p>`}</section>`:""}
  <section class="card"><h3>Similar times before</h3><p>${esc(t.analogueSummary)}</p><div class="grid">${analogues}</div>
  <p class="disclaimer">Analogues (when shown) include cases where little happened. Past cases are not a forecast.</p></section>`;
  app.querySelectorAll("[data-cite8]").forEach(btn=>{
    btn.addEventListener("click",()=>{
      const el=document.getElementById("cite8-"+btn.dataset.cite8);
      el.hidden=!el.hidden; btn.setAttribute("aria-expanded",String(!el.hidden));
    });
  });
  app.querySelectorAll("[data-cite]").forEach(btn=>{
    btn.addEventListener("click",()=>{
      const el=document.getElementById("cite-"+btn.dataset.cite);
      el.hidden=!el.hidden; btn.setAttribute("aria-expanded",String(!el.hidden));
    });
  });
}

function lookup(raw){
  const key=String(raw||"").trim().toUpperCase();
  if(!key) return;
  let t=DATA.tickers[key];
  if(!t){ const hits=Object.values(DATA.tickers).filter(x=>x.name.toUpperCase().includes(key));
    if(hits.length===1) t=hits[0]; }
  if(!t){ errorEl.textContent="Demo covers "+Object.keys(DATA.tickers).length+" tickers (search by ticker or company name, e.g. NVDA or Nvidia). The full version covers S&P 500 companies."; return; }
  q.value=t.ticker; render(t);
}

fetch("data.json").then(r=>{if(!r.ok)throw new Error("data.json "+r.status);return r.json();}).then(data=>{
  DATA=data;
  const list=document.getElementById("tickers");
  Object.values(data.tickers).forEach(t=>{
    const o=document.createElement("option"); o.value=t.ticker; o.label=t.name; list.appendChild(o);
    if(["NVDA","AAPL","JPM","XOM","CRWD","BF.B"].includes(t.ticker)){
      const b=document.createElement("button"); b.type="button"; b.className="chip"; b.textContent=t.ticker;
      b.addEventListener("click",()=>lookup(t.ticker)); chips.appendChild(b); }
  });
  lookup(data.tickers.NVDA ? "NVDA" : Object.keys(data.tickers)[0]);
}).catch(()=>{ errorEl.textContent="Could not load data.json — serve this folder over http (e.g. python3 -m http.server)."; });

q.addEventListener("keydown",e=>{ if(e.key==="Enter") lookup(q.value); });
q.addEventListener("change",()=>lookup(q.value));
