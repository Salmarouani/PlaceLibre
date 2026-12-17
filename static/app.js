// Interface sans framework : appels HTTP à l'API Flask.
const $ = id => document.getElementById(id);
const money = cents => (cents/100).toLocaleString("fr-MA",{style:"currency",currency:"MAD"});
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let selectedEvent = null, token = null, selectedSeat = "", hold = null, flow = 0;
const messages = {
  NOT_READY:"Inventaire indisponible : lancez seed.py.",
  NOT_ADMITTED:"Admission expirée. Rejoignez de nouveau la file.",
  NO_SEAT:"Plus de places disponibles pour le moment.",
  SEAT_UNAVAILABLE:"Cette place vient d'être prise. Essayez une autre place.",
  NO_RESERVATION:"Réservation absente ou expirée.",
  EXPIRED:"Réservation expirée. La place a été libérée.",
  ALREADY_USED:"Billet déjà utilisé : entrée refusée.",
  WRONG_EVENT:"Ce billet appartient à un autre événement.",
  TICKET_NOT_FOUND:"Billet introuvable.",
  UNAUTHORIZED:"Code agent incorrect.",
  DATABASE_UNAVAILABLE:"Base de données momentanément indisponible."
};
async function api(path, method="GET", body, headers={}) {
  const response = await fetch("/api"+path, {
    method, headers:{"Content-Type":"application/json",...headers},
    ...(body === undefined ? {} : {body:JSON.stringify(body)})
  });
  const json = await response.json();
  if (!response.ok) {
    const e = new Error(messages[json.code] || json.code || "Erreur API");
    e.code = json.code; throw e;
  }
  return json;
}
function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
}
function message(id, text, type="") {
  $(id).textContent=text;
  $(id).className="status "+type;
}
function metric(label,value) {
  const div=element("div",undefined,"metric");
  div.append(element("span",label),element("strong",String(value)));return div;
}
function showPage(name) {
  document.querySelectorAll(".page").forEach(p=>p.hidden=p.id!==name);
  message("global-error","");
  if(name==="stats") loadStats();
  if(name==="control") loadControlEvents();
}
document.querySelectorAll("[data-page]").forEach(b=>b.onclick=()=>showPage(b.dataset.page));

async function loadEvents() {
  try {
    const events=await api("/events");
    $("event-list").replaceChildren(...events.map(e=>{
      const card=element("article",undefined,"card");
      const prices=Object.values(e.tariffs);
      const button=element("button","Voir les places");
      button.onclick=()=>openEvent(e._id);
      card.append(element("span",e.kind,"category"),element("h3",e.name),
        element("p",e.date+" · "+e.capacity+" places"),
        element("p","À partir de "+money(Math.min(...prices))),button);
      return card;
    }));
    if(!events.length) message("global-error","Aucun événement. Lancez la commande seed.py.");
  }catch(e){message("global-error",e.message,"error");}
}
async function openEvent(id) {
  selectedEvent=id; token=null; selectedSeat=""; hold=null; ++flow;
  $("booking").hidden=false; $("join").hidden=false; $("join").disabled=false; $("join").textContent="Rejoindre la file d'attente";
  $("seat-panel").hidden=true;$("hold-panel").hidden=true;$("ticket-panel").hidden=true;
  message("booking-status","");
  try {await refreshEvent();$("booking").scrollIntoView({behavior:"smooth"});}
  catch(e){message("booking-status",e.message,"error");}
}
$("close-booking").onclick=()=>{++flow;$("booking").hidden=true;};
async function refreshEvent() {
  const id=selectedEvent;
  const detail=await api("/events/"+id);
  if(id!==selectedEvent)return;
  const e=detail.event, state=detail.inventory;
  $("event-name").textContent=e.name;
  $("event-info").textContent=e.date+" · "+detail.room.name;
  $("inventory").replaceChildren(metric("Disponibles",state.remaining),metric("Réservées",state.held),metric("Vendues",state.sold),metric("En file",state.waiting));
  renderSeats(detail);
}
function renderSeats(detail) {
  const available=new Set(detail.inventory.available);
  const sections=detail.room.sections;
  $("seats").replaceChildren();
  for(const section of sections){
    const box=element("div",undefined,"section-seats");
    box.append(element("h4",section+" — "+money(detail.event.tariffs[section])));
    const rows=new Map();
    detail.room.seats.filter(s=>s.section===section).forEach(s=>{
      if(!rows.has(s.row)){
        const row=element("div",undefined,"seat-row");row.append(element("b","R"+s.row));box.append(row);rows.set(s.row,row);
      }
      const b=element("button",String(s.number),"seat");
      b.title=s.id;b.setAttribute("aria-label",s.id);b.disabled=!available.has(s.id);
      if(s.id===selectedSeat)b.classList.add("chosen");
      b.onclick=()=>{
        selectedSeat=s.id;
        document.querySelectorAll(".seat.chosen").forEach(el=>el.classList.remove("chosen"));
        b.classList.add("chosen");
        $("seat-selected").textContent="Sélection : "+s.id+" — "+money(detail.event.tariffs[section]);
      };
      rows.get(s.row).append(b);
    });
    $("seats").append(box);
  }
}
$("join").onclick=async()=>{
  const current=++flow, id=selectedEvent;
  $("join").disabled=true;
  try{
    const order=await api("/events/"+id+"/queue","POST",{});
    if(current!==flow)return; token=order.token;
    while(current===flow){
      const state=await api("/events/"+id+"/queue/"+token);
      if(current!==flow)return;
      if(state.state==="ADMITTED"){
        message("booking-status","Votre tour ! Vous avez 60 secondes pour bloquer une place.","success");
        $("seat-panel").hidden=false;$("join").hidden=true;await refreshEvent();
        return;
      }
      if(state.state!=="WAITING")throw new Error(messages.NOT_ADMITTED);
      message("booking-status","Position dans la file : "+state.position);
      await sleep(700);
    }
  }catch(e){if(current===flow){message("booking-status",e.message,"error");$("join").disabled=false;}}
};
$("reserve").onclick=async()=>{
  const id=selectedEvent,current=flow;
  $("reserve").disabled=true;
  try{
    const r=await api("/events/"+id+"/reserve","POST",{token,seat:selectedSeat});
    if(current!==flow)return;
    hold=r.reservation;
    $("hold-info").textContent="Place "+hold.seat+" · "+money(hold.price_cents);
    $("seat-panel").hidden=true;$("hold-panel").hidden=false;$("confirm").disabled=false;
    message("booking-status","Place bloquée temporairement.","success");await refreshEvent();
    countdown(current);
  }catch(e){
    if(current!==flow)return;
    message("booking-status",e.message,"error");selectedSeat="";$("seat-selected").textContent="Sélectionnez une autre place ou laissez le choix automatique.";
    if(["NOT_ADMITTED","NO_SEAT","EXPIRED"].includes(e.code)){
      $("seat-panel").hidden=true;$("join").hidden=false;$("join").disabled=false;
    }
    try{await refreshEvent();}catch(_){/* Le message original est conservé. */}
  }finally{$("reserve").disabled=false;}
};
async function countdown(current){
  while(current===flow&&hold){
    const seconds=Math.max(0,Math.ceil((hold.expires_at-Date.now())/1000));
    $("countdown").textContent=String(Math.floor(seconds/60)).padStart(2,"0")+":"+String(seconds%60).padStart(2,"0");
    if(seconds===0){
      if($("confirm").disabled)return; // Une confirmation déjà en cours est résolue par Redis.
      ++flow;hold=null;$("hold-panel").hidden=true;$("join").hidden=false;$("join").disabled=false;
      message("booking-status",messages.EXPIRED,"error");
      try{await refreshEvent();}catch(_){}
      return;
    }
    await sleep(250);
  }
}
$("confirm").onclick=async()=>{
  const current=flow,id=selectedEvent;
  $("confirm").disabled=true;
  try{
    const r=await api("/events/"+id+"/confirm","POST",{token});
    if(current!==flow)return;
    hold=null;
    message("booking-status","Vente acceptée. Émission du billet en cours...");
    // Le billet ne devient utilisable qu'après son écriture dans MongoDB.
    let final;
    for(let i=0;i<60&&current===flow;i++){
      try{final=await api("/tickets/"+r.ticket.id);break;}
      catch(e){if(!["TICKET_NOT_FOUND","DATABASE_UNAVAILABLE"].includes(e.code))throw e;await sleep(500);}
    }
    if(current!==flow)return;
    if(!final)throw new Error("Billet en cours d'émission. Cliquez de nouveau sur Confirmer (sans double achat).");
    const t=final.ticket;
    $("hold-panel").hidden=true;$("ticket-panel").hidden=false;
    $("ticket-info").replaceChildren(element("h2",t.event_name),element("p",t.event_date),
      element("p","Place "+t.seat_id+" · "+money(t.price_cents)),element("p",t._id));
    $("ticket-qr").src=t.qr_url;$("qr-download").href=t.qr_url;
    message("booking-status","Achat confirmé et billet enregistré !","success");await refreshEvent();
  }catch(e){
    if(current!==flow)return;
    message("booking-status",e.message,"error");$("confirm").disabled=false;
    if(["EXPIRED","NO_RESERVATION"].includes(e.code)){
      hold=null;$("hold-panel").hidden=true;$("join").hidden=false;$("join").disabled=false;
      try{await refreshEvent();}catch(_){}
    }
  }
};
$("print-ticket").onclick=()=>window.print();
async function loadControlEvents(){
  try{
    const events=await api("/events");
    $("check-event").replaceChildren(...events.map(e=>{
      const o=element("option",e.name);o.value=e._id;return o;
    }));
  }catch(e){message("control-result",e.message,"error");}
}
$("control-form").onsubmit=async e=>{
  e.preventDefault();
  let id=$("ticket-id").value.trim();
  try {const url=new URL(id);id=url.searchParams.get("ticket")||id;}catch(_){}
  try{
    const result=await api("/control","POST",{ticket_id:id,event_id:$("check-event").value},{"X-Staff-Pin":$("staff-pin").value});
    message("control-result","ENTRÉE AUTORISÉE — place "+result.seat_id,"success");
  }catch(err){message("control-result",err.message,"error");}
};
async function loadStats(){
  try{
    const rows=await api("/stats");
    $("stats-metrics").replaceChildren(metric("Billets émis",rows.reduce((a,r)=>a+r.sold,0)),
      metric("Recettes",money(rows.reduce((a,r)=>a+r.revenue_cents,0))),
      metric("Entrées validées",rows.reduce((a,r)=>a+r.checked_in,0)));
    $("stats-table").replaceChildren(...rows.map(r=>{
      const tr=element("tr");
      [r.name,r.capacity,r.sold,r.occupancy_pct+" %",money(r.revenue_cents),r.checked_in].forEach((v,i)=>{
        const td=element("td",String(v));
        if(i===3){const p=element("progress");p.max=100;p.value=r.occupancy_pct;td.append(p);}
        tr.append(td);
      });return tr;
    }));
  }catch(e){message("global-error",e.message,"error");}
}
$("refresh-stats").onclick=loadStats;
if(document.body.dataset.control==="yes"){
  $("ticket-id").value=new URLSearchParams(location.search).get("ticket")||"";
  showPage("control");
}else loadEvents();
