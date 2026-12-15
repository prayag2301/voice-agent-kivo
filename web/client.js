const byId = (id) => document.getElementById(id);
const connect = byId("connect");
const status = byId("status");
const audio = byId("audio");
const canvas = byId("crm");
const record = byId("record");
const transcript = byId("transcript");
const steps = byId("steps");
const chat = byId("chat");
const input = byId("message");
const send = byId("send");
const interim = byId("interim");
const scrolling = new Set();

let current = null;
let mode = "voice";
function controls() {
  const active = Boolean(current);
  const text = mode === "text";
  byId("mic").setAttribute("aria-pressed", String(!text));
  byId("text").setAttribute("aria-pressed", String(text));
  byId("mic").disabled = current?.mode === "text";
  byId("mic").title = byId("mic").disabled ? "Disconnect to start a microphone session" : "Microphone mode";
  byId("panel").hidden = !active && !transcript.children.length;
  chat.hidden = !active || !text;
  byId("expand").hidden = byId("panel").hidden;
  const idle = !active && byId("panel").hidden && !byId("placeholder").hidden;
  const dockHost = byId(idle ? "placeholder" : "toolbar");
  const dock = connect.parentElement;
  if (dock.parentElement !== dockHost) dockHost.append(dock);
  connect.textContent = active ? "Disconnect" : "Connect";
  for (const track of current?.mic?.getAudioTracks() || []) track.enabled = !text;
}
function selectMode(next) {
  mode = next;
  document.body.classList.remove("expanded");
  updateExpand();
  controls();
  if (!chat.hidden) input.focus();
}
byId("mic").onclick = () => selectMode("voice");
byId("text").onclick = () => selectMode("text");
function updateExpand() {
  const expanded = document.body.classList.contains("expanded");
  const button = byId("expand");
  button.title = expanded ? "Show conversation" : "Expand CRM";
  button.setAttribute("aria-label", button.title);
  button.setAttribute("aria-pressed", String(expanded));
}
byId("expand").onclick = () => {
  document.body.classList.toggle("expanded");
  updateExpand();
};
let latestImage = null;
let painting = false;

function append(list, label, text, error = false) {
  const item = document.createElement("li");
  if (error) item.dataset.error = "";
  if (label) {
    const title = document.createElement("strong");
    title.textContent = label;
    item.append(title);
  }
  item.append(document.createTextNode(text));
  const atEnd = !scrolling.has(list) && list.scrollHeight - list.scrollTop - list.clientHeight < 60;
  list.append(item);
  if (atEnd) {
    scrolling.add(list);
    requestAnimationFrame(() => {
      scrolling.delete(list);
      list.scrollTop = list.scrollHeight;
    });
  }
  return item;
}

async function draw(session, blob) {
  latestImage = {session, blob};
  if (painting) return;
  painting = true;
  try {
    while (latestImage) {
      const next = latestImage;
      latestImage = null;
      const image = await createImageBitmap(next.blob);
      if (current === next.session) {
        if (canvas.width !== image.width) canvas.width = image.width;
        if (canvas.height !== image.height) canvas.height = image.height;
        canvas.getContext("2d").drawImage(image, 0, 0);
        byId("placeholder").hidden = true;
      }
      image.close();
    }
  } finally {
    painting = false;
  }
}

function stop(session, message = "Disconnected") {
  if (current !== session) return;
  current = null;
  for (const timer of session.cues) clearTimeout(timer);
  session.ws?.close();
  session.pc?.close();
  session.mic?.getTracks().forEach((track) => track.stop());
  audio.srcObject = null;
  audio.muted = true;
  status.textContent = message;
  controls();
  if (!byId("placeholder").hidden) byId("screen-hint").textContent = "Connect to open the live dashboard.";
  send.disabled = false;
  interim.hidden = true;
}

function cut(session, epoch) {
  if (epoch <= session.epoch) return;
  session.epoch = epoch;
  audio.muted = true;
  for (const timer of session.cues) clearTimeout(timer);
  session.cues.clear();
  // Drop only the sentences that never played; a reply's bubble goes once it is empty.
  for (const part of session.queued.values()) {
    const bubble = part.parentElement;
    part.remove();
    if (bubble && !bubble.querySelector("span")) {
      bubble.remove();
      for (const [reply, item] of session.replies) if (item === bubble) session.replies.delete(reply);
    }
  }
  session.queued.clear();
  status.textContent = "Listening";
}

function rtcMessage(session, event) {
  if (current !== session) return;
  const message = JSON.parse(event.data);
  if (message.type === "playback-cut") {
    cut(session, message.epoch);
  } else if (message.type === "playback-audio" && message.epoch >= session.epoch) {
    session.epoch = message.epoch;
    audio.muted = false;
    audio.play().catch(() => { status.textContent = "Click to allow playback"; });
  } else if (message.type === "playback-played" && message.epoch === session.epoch && !audio.muted) {
    // Give the last samples time to leave Chrome's receiver and output buffers.
    const timer = setTimeout(() => {
      session.cues.delete(timer);
      if (current === session && session.epoch === message.epoch && !audio.muted && !audio.paused) {
        session.ws.send(JSON.stringify({type: "heard", cue: message.cue, epoch: message.epoch}));
      }
    }, 140);
    session.cues.add(timer);
  }
}

async function serverMessage(session, event) {
  if (current !== session) return;
  if (event.data instanceof Blob) {
    await draw(session, event.data);
    return;
  }
  const message = JSON.parse(event.data);
  switch (message.type) {
    case "answer":
      await session.pc.setRemoteDescription({type: "answer", sdp: message.sdp});
      break;
    case "ready":
      session.ready = true;
      send.disabled = false;
      status.textContent = message.mode === "text" ? "Text chat" : "Listening";
      break;
    case "working":
      status.textContent = message.text;
      break;
    case "user_preview":
      interim.textContent = message.text;
      interim.hidden = !message.text;
      break;
    case "user":
      interim.hidden = true;
      if (session.mode === "text") status.textContent = "Working…";
      append(transcript, "You", message.text);
      break;
    case "assistant_queued":
      if (message.epoch >= session.epoch) {
        // One bubble per agent reply; each spoken sentence is a span inside it.
        let bubble = session.replies.get(message.reply);
        if (!bubble || !bubble.isConnected) {
          bubble = append(transcript, "Agent", "");
          session.replies.set(message.reply, bubble);
        }
        const part = document.createElement("span");
        part.textContent = (bubble.querySelector("span") ? " " : "") + message.text;
        part.dataset.pending = "";
        bubble.append(part);
        session.queued.set(message.cue, part);
        if (transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 120) {
          transcript.scrollTop = transcript.scrollHeight;
        }
      }
      break;
    case "assistant": {
      const queued = session.queued.get(message.cue);
      if (queued) {
        delete queued.dataset.pending;
        session.queued.delete(message.cue);
      } else {
        append(transcript, "Agent", message.text);
      }
      break;
    }
    case "step":
      append(steps, "", message.text, !message.ok);
      break;
    case "interrupted":
      cut(session, message.epoch);
      break;
    case "record": {
      const url = new URL(message.url);
      if (["http:", "https:"].includes(url.protocol)) {
        record.href = url.href;
        record.hidden = false;
      }
      break;
    }
    case "error":
      stop(session, message.text);
      break;
    case "ended":
      stop(session, "Session ended");
      break;
  }
}

async function completeIce(pc) {
  if (pc.iceGatheringState === "complete") return;
  await new Promise((resolve) => {
    function changed() {
      if (pc.iceGatheringState === "complete") {
        pc.removeEventListener("icegatheringstatechange", changed);
        resolve();
      }
    }
    pc.addEventListener("icegatheringstatechange", changed);
  });
}

async function openSocket(session) {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = session.ws = new WebSocket(`${protocol}//${location.host}/session`);
  ws.addEventListener("message", (event) => {
    serverMessage(session, event).catch(() => stop(session, "The connection dropped."));
  });
  ws.addEventListener("close", () => stop(session, "Disconnected"));
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, {once: true});
    ws.addEventListener("error", reject, {once: true});
  });
  return ws;
}

async function start(mode) {
  const session = {mode, epoch: -1, cues: new Set(), queued: new Map(), replies: new Map()};
  current = session;
  send.disabled = true;
  audio.muted = false;
  status.textContent = "Connecting";
  controls();
  byId("screen-hint").textContent = "Opening the live dashboard…";
  record.hidden = true;
  transcript.replaceChildren();
  steps.replaceChildren();
  interim.hidden = true;
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  byId("placeholder").hidden = false;
  try {
    if (mode === "text") {
      const ws = await openSocket(session);
      if (current === session) ws.send(JSON.stringify({type: "start_text"}));
      return;
    }
    if (!navigator.mediaDevices) throw new Error("Open this page over HTTPS or localhost to use the microphone.");
    session.mic = await navigator.mediaDevices.getUserMedia({
      audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true},
    });
    if (current !== session) {
      session.mic.getTracks().forEach((track) => track.stop());
      return;
    }
    controls();
    const network = await fetch("/voice/network");
    if (!network.ok) throw new Error("Couldn’t load the voice connection settings.");
    const rtcConfig = await network.json();
    if (current !== session) return;
    const pc = session.pc = new RTCPeerConnection(rtcConfig);
    pc.addTrack(session.mic.getAudioTracks()[0], session.mic);
    pc.addEventListener("track", ({track, receiver}) => {
      if ("jitterBufferTarget" in receiver) receiver.jitterBufferTarget = 40;
      audio.srcObject = new MediaStream([track]);
      audio.play().catch(() => {});
    });
    const channel = pc.createDataChannel("chat");
    channel.addEventListener("message", (event) => rtcMessage(session, event));
    await pc.setLocalDescription(await pc.createOffer());
    await completeIce(pc);
    if (current !== session) return;
    if (!pc.localDescription.sdp.includes("a=candidate:")) {
      throw new Error("The audio connection is unavailable. Reconnect or select text mode.");
    }
    const ws = await openSocket(session);
    // Optional recognizer choice for comparing models, e.g. /?stt=flux or /?stt=nova-3.
    const stt = new URLSearchParams(location.search).get("stt");
    if (current === session) ws.send(JSON.stringify({type: "offer", sdp: pc.localDescription.sdp, stt}));
  } catch (error) {
    stop(session, error.message || "Couldn't connect to the demo.");
  }
}

connect.addEventListener("click", () => {
  if (current) stop(current);
  else void start(mode);
});

chat.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text || send.disabled) return;
  if (current?.ready && current.ws.readyState === WebSocket.OPEN) {
    if (current.mode === "text") send.disabled = true;
    current.ws.send(JSON.stringify({type: "text", text}));
  } else {
    return;
  }
  input.value = "";
  input.focus();
});
