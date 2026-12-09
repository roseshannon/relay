// Gmail connector: your real Gmail through Relay's server, which reaches Gmail with your connected account
// (no sign-in happens in this page). The server brings in inbox conversations from the last 30 days; this file
// swaps Relay's sample emails for them, archives in Gmail when you archive here, and sends your replies.
const Gmail = (() => {
  let connected = false, syncing = false, me = '', accounts = [], lastError = null;

  function merge(fresh){
    const freshIds = new Set(fresh.map(x=>x.id));
    // Keep a thread you archived or snoozed here even though Gmail no longer lists it in the inbox, so Undo still works.
    messages = messages.filter(x => x.source!=='email' ||
      (x.connector==='gmail' && !freshIds.has(x.id) && (state.done.has(x.id) || state.snoozed.has(x.id))));
    messages.push(...fresh);
  }
  async function load(){
    const d = await (await fetch('/api/gmail/messages')).json();
    syncing = !!d.syncing; lastError = d.error || null;
    if(d.synced_at){ connected = true; me = d.me || me; accounts = d.accounts && d.accounts.length ? d.accounts : [me]; SOURCES.email.connected = true; SOURCES.email.account = accounts.join(', '); merge(d.messages || []); render(); }
    return d;
  }
  async function sync(){
    await fetch('/api/gmail/sync', {method:'POST'}); syncing = true;
    for(let i=0; i<120 && syncing; i++){ await new Promise(r=>setTimeout(r, 2500)); await load(); }
    if(lastError) toast(lastError, false);
  }
  async function post(path, body){
    const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const d = await r.json().catch(()=>({}));
    if(!r.ok || !d.ok) throw new Error(d.error || 'Gmail didn’t accept that');
  }
  const archive   = x => post('/api/gmail/archive', {threadId: x.gmail.threadId, archived: true});
  const unarchive = x => post('/api/gmail/archive', {threadId: x.gmail.threadId, archived: false});
  const reply     = (x, text) => post('/api/gmail/reply', {threadId: x.gmail.threadId, text});
  const setUnread = async () => {};   // read state stays in Relay for now

  load().then(()=>sync()).catch(()=>{});
  setInterval(()=>{ if(!syncing) sync().catch(()=>{}); }, 3*60*1000);
  return {load, sync, archive, unarchive, reply, setUnread,
          connected: () => connected, wasConnected: () => false, account: () => me, accounts: () => accounts,
          // The old in-page Google sign-in is gone; connecting now happens through Imbue Studio.
          clientId: () => '', extractClientId: () => '', forgetClientId(){}, disconnect(){},
          connect: () => Promise.reject(new Error('Ask Relay’s assistant in chat to connect Gmail.'))};
})();
CONNECTORS.gmail = Gmail;
