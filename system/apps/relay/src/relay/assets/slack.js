// Slack connector: your real Slack through Relay's server (which reaches Slack with your connected account).
// The server brings in the last 60 days: every DM and group chat, channel messages that mention you, and any
// channel your notes name. This file swaps Relay's sample Slack messages for those, and sends your replies.
const Slack = (() => {
  let connected = false, syncing = false, team = '', lastError = null;
  const ANNOUNCE_KEEP_DAYS = 7;   // @here / @channel posts older than this go straight to Archived

  function merge(fresh){
    const freshIds = new Set(fresh.map(x=>x.id));
    // Keep a real conversation you archived or snoozed here even if Slack stops returning it, so Undo still works.
    messages = messages.filter(x => x.source!=='slack' ||
      (x.connector==='slack' && !freshIds.has(x.id) && (state.done.has(x.id) || state.snoozed.has(x.id))));
    const old = Date.now() - ANNOUNCE_KEEP_DAYS*86400000;
    for(const x of fresh){ if(x.broadcast && x.time < old && !(typeof moved!=='undefined' && moved[x.id])) state.done.add(x.id); }
    messages.push(...fresh);
  }
  async function load(){
    const d = await (await fetch('/api/slack/messages')).json();
    syncing = !!d.syncing; lastError = d.error || null;
    if(d.synced_at && !Object.keys(PEOPLE).length){ fetch('/api/slack/people').then(r=>r.json()).then(pp=>{ PEOPLE=pp.users||{}; MY_SLACK={...(pp.me||{}), team: pp.me?.team||team}; }).catch(()=>{}); }
    if(d.synced_at){ connected = true; team = d.me?.team || team; SOURCES.slack.connected = true; SOURCES.slack.account = team ? `${team} workspace` : 'Connected'; merge(d.messages || []); render(); }
    return d;
  }
  async function sync(){
    const channels = (typeof compiledRules!=='undefined' ? compiledRules : []).filter(r=>r.kind==='channel').map(r=>r.value);
    await fetch('/api/slack/sync', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({channels})});
    syncing = true;
    for(let i=0; i<90 && syncing; i++){ await new Promise(r=>setTimeout(r, 3000)); await load(); }
    if(lastError) toast(lastError, false);
  }
  async function reply(x, text){
    const r = await fetch('/api/slack/reply', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({channel: x.slack.channel, text, thread_ts: x.slack.ts ? x.slack.thread_ts : null})});
    const d = await r.json().catch(()=>({}));
    if(!r.ok || !d.ok) throw new Error(d.error || 'Couldn’t send to Slack');
  }
  // Slack has no archive or snooze of its own; those stay in Relay.
  const archive = async () => {}, unarchive = async () => {}, setUnread = async () => {};

  load().then(()=>sync()).catch(()=>{});
  setInterval(()=>{ if(!syncing) sync().catch(()=>{}); }, 3*60*1000);
  return {load, sync, reply, archive, unarchive, setUnread, connected: () => connected, syncing: () => syncing};
})();
CONNECTORS.slack = Slack;
