"use strict";
const $ = id => document.getElementById(id);
const pad = n => String(n).padStart(2, "0");
const iso = d => [d.getFullYear(), pad(d.getMonth()+1), pad(d.getDate())].join("-");
const validDate = s => /^\d{4}-\d\d-\d\d$/.test(s) && iso(new Date(s+"T12:00")) === s;
const text = s => String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const empty = {version:1, currency:"USD", trades:[], sessions:{}};
let db, state, selected = iso(new Date()), inR = false, editing, photos, pending;
const report = error => alert(error.message || String(error));
const guard = fn => async event => {
    event.preventDefault();
    try { await fn(event); } catch(error) { report(error); }
};

function openJournal() {
    const request = indexedDB.open("fis-trading-journal", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("journal");
    request.onerror = () => $("notice").textContent = "Unable to open the journal. Enable browser storage and reload.";
    request.onsuccess = () => {
        db = request.result;
        const read = db.transaction("journal").objectStore("journal").get("data");
        read.onerror = request.onerror;
        read.onsuccess = () => {
            state = read.result || empty;
            loadNotes();
            render();
            document.querySelector("main").inert = false;
        };
    };
}

// Commit the revision and its attachments atomically. Reject stale tabs.
async function save(next) {
    const revision = state.revision;
    next = {...next, revision:crypto.randomUUID()};
    await new Promise((resolve,reject) => {
        const tx = db.transaction("journal","readwrite");
        const store = tx.objectStore("journal");
        const read = store.get("data");
        read.onsuccess = () => {
            if (read.result?.revision !== revision) return tx.abort();
            try { store.put(next,"data"); } catch(e) { reject(e); tx.abort(); }
        };
        tx.onabort = () => reject(tx.error || Error("Journal changed in another tab. Reload before saving."));
        tx.oncomplete = resolve;
    });
    state = next;
    render();
}
const value = t => inR ? Math.round(t.pnl*100)/Math.round(t.risk*100) : t.pnl;
const total = rows => inR ? rows.reduce((sum,t)=>sum+value(t),0) :
    rows.reduce((sum,t)=>sum+Math.round(t.pnl*100),0)/100;
const colour = n => n > 0 ? "win" : n < 0 ? "loss" : "";
function money(n) {
    return inR ? n.toFixed(2)+"R" : n.toLocaleString("en-US",{style:"currency",currency:state.currency});
}
function amount(n) { return '<b class="'+colour(n)+'">'+money(n)+'</b>'; }
const rate = rows => rows.length ? (100*rows.filter(t=>t.pnl>0).length/rows.length).toFixed(1)+"%" : "—";
function table(headers, rows) {
    return '<table><thead><tr>'+headers.map(h=>'<th>'+h+'</th>').join("")+
        '</tr></thead><tbody>'+rows.map(row=>'<tr>'+row.map(c=>'<td>'+c+'</td>').join("")+'</tr>').join("")+'</tbody></table>';
}
function render() {
    $("notice").textContent = "Saved in this browser only · Back up before clearing site data or changing browser or port.";
    $("currency").value = state.currency;
    $("currency").disabled = !!state.trades.length;
    $("unit").textContent = inR ? "Show "+state.currency : "Show R";
    const month = selected.slice(0,7);
    const first = new Date(month+"-01T12:00");
    $("month").textContent = first.toLocaleDateString("en-GB",{month:"long",year:"numeric"});
    const rows = state.trades.filter(t=>t.date.startsWith(month));
    $("stats").innerHTML = [["Net P&L",amount(total(rows))],["Trades",rows.length],["Win rate",rate(rows)],
        ["Average trade",rows.length ? amount(total(rows)/rows.length) : "—"]]
        .map(([key,v])=>'<div><small>'+key+'</small><b>'+v+'</b></div>').join("");
    let html = "Mon Tue Wed Thu Fri Sat Sun".split(" ").map(d=>"<small>"+d+"</small>").join("");
    html += "<i></i>".repeat((first.getDay()+6)%7);
    for(let d = first; iso(d).startsWith(month); d.setDate(d.getDate()+1)) {
        const key = iso(d), trades = rows.filter(t=>t.date===key), sum = total(trades);
        html += `<button data-day="${key}" aria-pressed="${key===selected}" class="${colour(sum)}">
            ${d.getDate()}${state.sessions[key]?" •":""}<b>${trades.length?money(sum):""}</b></button>`;
    }
    $("calendar").innerHTML = html;
    $("day").textContent = new Date(selected+"T12:00").toLocaleDateString("en-GB",{weekday:"long",day:"numeric",month:"short"});
    const day = rows.filter(t=>t.date===selected);
    $("summary").innerHTML = day.length+" trades · "+amount(total(day));
    renderLog();
}
function breakdown(rows, key) {
    const groups = new Map();
    for(const t of rows) {
        const tags = key==="setup" ? [t.setup || "Unspecified"] : t.mistakes.split(",");
        for(const tag of new Set(tags.map(s=>s.trim().toLowerCase()).filter(Boolean))) {
            if(!groups.has(tag)) groups.set(tag,[]);
            groups.get(tag).push(t);
        }
    }
    $(key==="setup"?"setups":"mistakes").innerHTML = groups.size ?
        table(["Tag","Trades","Win rate","Net"],Array.from(groups,([k,g])=>[text(k),g.length,rate(g),amount(total(g))])) :
        "<p>No tags in this selection.</p>";
}
function renderLog() {
    const prefix = [selected.slice(0,7),selected,""][$("scope").selectedIndex];
    const q = $("search").value.trim().toLowerCase();
    const rows = state.trades.filter(t=>t.date.startsWith(prefix) &&
        [t.symbol,t.setup,t.mistakes].join(" ").toLowerCase().includes(q)).sort((a,b)=>b.date.localeCompare(a.date));
    $("log").innerHTML = rows.length ? table(["Date","Symbol","Side","Setup","Mistakes","Grade","Net","Risk",""],
        rows.map(t=>[t.date,text(t.symbol),t.side,text(t.setup),text(t.mistakes),t.grade,amount(value(t)),inR?"1R":money(t.risk),
            `<button data-edit="${t.id}">Edit</button>`])) : "<p>No matching trades. Log a trade or import a CSV to get started.</p>";
    breakdown(rows,"setup");
    breakdown(rows,"mistakes");
    $("gallery").replaceChildren();
    for(const t of rows.filter(t=>Math.sign(t.pnl)===[1,-1,0][$("folder").selectedIndex])) {
        for(const src of t.images) thumbnail("gallery",src,t.date+" · "+t.symbol,()=>{
            $("viewer").querySelector("img").src = src;
            $("viewer").showModal();
        });
    }
    if(!$("gallery").childElementCount) $("gallery").textContent = "No screenshots in this folder.";
}
function thumbnail(parent,src,label,action) {
    const button = document.createElement("button"), image = new Image();
    image.src = src;
    button.type = "button";
    button.append(image,label);
    button.onclick = action;
    $(parent).append(button);
}
const session = $("session");
function loadNotes() {
    for(const key of ["plan","review"]) session.elements[key].value = state.sessions[selected]?.[key] || "";
}
function dirty() {
    return ["plan","review"].some(k=>session.elements[k].value !== (state.sessions[selected]?.[k] || ""));
}
function selectDay(day) {
    if(day!==selected && dirty() && !confirm("Discard unsaved session notes?")) return false;
    if(day!==selected) { selected = day; loadNotes(); }
    render();
    return true;
}
window.onbeforeunload = e => { if(state && dirty()) { e.preventDefault(); e.returnValue = true; } };
session.onsubmit = guard(async()=>{
    const notes = Object.fromEntries(new FormData(session));
    const sessions = {...state.sessions,[selected]:notes};
    if(!notes.plan && !notes.review) delete sessions[selected];
    await save({...state,sessions});
    $("notice").textContent = "Session saved for "+selected;
});
$("calendar").onclick = e => {
    const day = e.target.closest("button")?.dataset.day;
    if(day && selectDay(day)) { $("scope").selectedIndex = 1; renderLog(); }
};
function shift(n) {
    const d = new Date(selected+"T12:00");
    d.setMonth(d.getMonth()+n,1);
    selectDay(iso(d));
}
$("prev").onclick = ()=>shift(-1);
$("next").onclick = ()=>shift(1);
$("today").onclick = ()=>selectDay(iso(new Date()));
$("unit").onclick = ()=>{ inR = !inR; render(); };
$("currency").onchange = guard(()=>save({...state,currency:$("currency").value}));
$("search").oninput = $("scope").onchange = $("folder").onchange = renderLog;
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());

const form = $("trade");
const imagePattern = /^data:image\/(png|jpeg|webp);base64,[a-zA-Z0-9+/]+={0,2}$/;
function validate(t) {
    if(!validDate(t.date) || !t.symbol.trim() || !["Long","Short",""].includes(t.side) ||
        !["","A+","A","A-","B+","B","B-"].includes(t.grade) ||
        ![t.pnl,t.risk].every(n=>Number.isFinite(n) && Math.abs(n)<1e12 && Math.round(n*100)/100===n) ||
        t.risk<=0 || !/^[a-f0-9-]{36}$/.test(t.id) ||
        ![t.setup,t.mistakes,t.notes,t.symbol,t.date,t.id].every(s=>typeof s==="string") ||
        !Array.isArray(t.images) || !t.images.every(s=>typeof s==="string" && imagePattern.test(s)))
        throw Error("Check date, symbol, side, grade, net P&L and positive risk. Use at most two decimal places.");
    return t;
}
function showPhotos() {
    $("existing").replaceChildren();
    photos.forEach((photo,i)=>thumbnail("existing",photo,"Remove image",()=>{
        photos.splice(i,1);
        showPhotos();
    }));
}
function edit(t) {
    form.reset();
    editing = t;
    photos = [...(t?.images || [])];
    showPhotos();
    $("title").textContent = (t?"Edit":"Log")+" trade · "+state.currency;
    $("remove").hidden = !t;
    for(const [key,v] of Object.entries(t || {date:selected})) {
        if(form.elements[key]?.name === key) form.elements[key].value = v;
    }
    $("editor").showModal();
}
$("add").onclick = ()=>edit();
$("log").onclick = e => {
    if(e.target.dataset.edit) edit(state.trades.find(t=>t.id===e.target.dataset.edit));
};
function readImage(file) {
    return new Promise((resolve,reject)=>{
        const reader = new FileReader();
        reader.onload = ()=>resolve(reader.result);
        reader.onerror = ()=>reject(reader.error);
        reader.readAsDataURL(file);
    });
}
form.onsubmit = guard(async()=>{
    const fields = Object.fromEntries(new FormData(form));
    const t = validate({...fields,id:editing?.id || crypto.randomUUID(),symbol:fields.symbol.trim().toUpperCase(),
        pnl:Number(fields.pnl),risk:Number(fields.risk),images:[...photos,...await Promise.all([...$("images").files].map(readImage))]});
    if(editing?.source!==undefined) t.source = editing.source;
    const trades = editing ? state.trades.map(row=>row.id===t.id?t:row) : [t,...state.trades];
    await save({...state,trades});
    $("editor").close();
    selectDay(t.date);
});
$("remove").onclick = guard(async()=>{
    if(!confirm("Delete this trade and its screenshots?")) return;
    await save({...state,trades:state.trades.filter(t=>t.id!==editing.id)});
    $("editor").close();
});

function csvRows(source) {
    const rows = [];
    let row = [], field = "", quoted = false;
    for(let i=0;i<source.length;i++) {
        const c = source[i];
        if(c==='"') {
            if(quoted && source[i+1]==='"') { field+='"'; i++; }
            else quoted = !quoted;
        } else if(!quoted && (c==="," || c==="\n")) {
            row.push(field.trim());
            field = "";
            if(c==="\n") {
                if(row.some(Boolean)) rows.push(row);
                row = [];
            }
        } else field += c;
    }
    if(quoted) throw Error("Unclosed CSV quote.");
    return rows;
}
function number(s) {
    const symbol = s.match(/[$£€]/)?.[0];
    if(symbol && symbol!==({USD:"$",GBP:"£",EUR:"€"})[state.currency]) throw Error("Currency differs from journal.");
    const raw = s.replace(/[$£€]/g,"").trim().replace(/^\((.*)\)$/,"-$1");
    if(!/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(raw)) throw Error("Invalid amount "+s);
    return Number(raw.replaceAll(",",""));
}
function parseCSV(source,order,fallback) {
    const [header,...rows] = csvRows(source.replace(/^\uFEFF/,"")+"\n");
    if(!rows.length) throw Error("No trade rows found.");
    const keys = header.map(k=>k.toLowerCase().replace(/[^a-z0-9]/g,""));
    return rows.map((row,i)=>{
        try {
            if(row.length!==header.length) throw Error("Column count differs from header.");
            const get = (...aliases)=>aliases.map(k=>row[keys.indexOf(k)]).find(Boolean) || "";
            let date = get("date","tradedate","exitdate","exittime","closetime","exitedat","soldtimestamp","closingtime").split(/[ T]/)[0];
            if(date.includes("/")) {
                const [a,b,y] = date.split("/");
                date = [y,...(order==="MDY"?[a,b]:[b,a]).map(pad)].join("-");
            }
            const side = get("side","marketpos","marketposition","direction","type").toLowerCase();
            const net = get("netpnl","netpl","netprofit","netprofitloss","net");
            const gross = get("pnl","pl","profit","profitloss");
            const costs = net ? 0 : ["fees","commission","commissions","exchangefee","nfafee","clearingfee"]
                .reduce((sum,k)=>sum+Math.abs(number(get(k)||"0")),0);
            return validate({id:crypto.randomUUID(),date,symbol:get("symbol","instrument","contract","ticker").toUpperCase(),
                side:({long:"Long",buy:"Long",short:"Short",sell:"Short"})[side] ?? side,
                pnl:net?number(net):Math.round((number(gross)-costs)*100)/100,risk:number(get("risk","initialrisk")||fallback),
                setup:get("setup","strategy"),mistakes:get("mistakes","mistake"),notes:get("notes","note"),
                grade:get("grade").toUpperCase(),images:[],source:get("tradeid","id","tradeno","exittime","exitedat","closetime")});
        } catch(e) { throw Error("Row "+(i+2)+" — "+e.message); }
    });
}
$("files").onclick = ()=>{
    $("csv").oninput();
    $("transfer").showModal();
};
$("template").href = "data:text/csv;charset=utf-8,"+encodeURIComponent("date,symbol,side,net_pnl,risk,setup,mistakes,grade,notes\n");
$("csv").oninput = ()=>{
    pending = null;
    $("commit").hidden = true;
    $("preview").replaceChildren();
};
$("csv").onsubmit = guard(async()=>{
    $("csv").oninput();
    const fields = $("csv").elements;
    const rows = parseCSV(await $("file").files[0].text(),fields.order.value,fields.fallback.value);
    const fingerprint = t=>JSON.stringify([t.date,t.symbol,t.source || [t.setup,t.mistakes,t.notes,t.grade],t.pnl,t.side]);
    const known = new Map();
    for(const t of state.trades.filter(t=>t.source!==undefined)) {
        const key = fingerprint(t);
        known.set(key,(known.get(key)||0)+1);
    }
    pending = rows.filter(t=>{
        const key = fingerprint(t);
        if(!known.get(key)) return true;
        known.set(key,known.get(key)-1);
        return false;
    });
    $("preview").innerHTML = "<p>"+pending.length+" new · "+(rows.length-pending.length)+" duplicates skipped. Check fees and dates before importing. Generic profit columns are treated as gross, less listed fees and commissions.</p>"+
        table(["Date","Symbol","Net "+state.currency,"Risk"],pending.map(t=>[t.date,text(t.symbol),t.pnl.toFixed(2),t.risk.toFixed(2)]));
    $("commit").hidden = !pending.length;
});
$("commit").onclick = guard(async()=>{
    if(!pending?.length) return;
    const latest = pending.map(t=>t.date).sort().at(-1);
    await save({...state,trades:[...pending,...state.trades]});
    $("csv").oninput();
    $("transfer").close();
    $("scope").selectedIndex = 0;
    selectDay(latest);
});
$("backup").onclick = ()=>{
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(state)],{type:"application/json"}));
    a.download = "fis-journal-"+iso(new Date())+".json";
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
};
$("restore").onchange = guard(async e=>{
    const file = e.target.files[0];
    e.target.value = "";
    if(!file) return;
    const data = JSON.parse(await file.text());
    if(data.version!==1 || !["USD","GBP","EUR"].includes(data.currency) ||
       !Array.isArray(data.trades) || new Set(data.trades.map(t=>validate(t).id)).size!==data.trades.length ||
       !data.sessions || Object.getPrototypeOf(data.sessions)!==Object.prototype ||
       !Object.entries(data.sessions).every(([day,s])=>validDate(day) && typeof s.plan==="string" && typeof s.review==="string"))
        throw Error("Invalid journal backup.");
    if(!confirm("Replace all current trades, screenshots and notes with "+data.trades.length+" trades and "+
        Object.keys(data.sessions).length+" sessions from this backup?")) return;
    await save(data);
    loadNotes();
    $("csv").oninput();
    $("transfer").close();
});
document.querySelector("main").inert = true;
openJournal();
