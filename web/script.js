const messageInput = document.getElementById("messageInput");
const sendButton = document.getElementById("sendButton");
const continueButton = document.getElementById("continueButton");
const messagesContainer = document.getElementById("messagesContainer");
const typingIndicator = document.getElementById("typingIndicator");
const chatTitle = document.querySelector(".chat-title");
const chatHistory = document.querySelector(".chat-history");
const greetingMessage = document.getElementById("greetingMessage");
const dom = ChatDom.bind({
  messagesContainer: messagesContainer,
  typingIndicator: typingIndicator,
  greetingMessage: greetingMessage,
  chatHistory: chatHistory,
});
const ASK_PATH = "/api/ask";
const CONVERSATIONS_PATH = "/api/conversations";
const TITLE_LIMIT = 24;
const UNTITLED = "新对话";
const ANSWER_FAILED = "回答失败";
const OFFLINE_NOTICE = "连不上本机服务。";
const DELETE_FAILED = "没有删除这场对话。";
const USER_ROLE = "user";
const ASSISTANT_ROLE = "assistant";
const PAUSE_ICON = "fas fa-pause";
const SEND_ICON = "fas fa-arrow-up";
let conversations = [];
let messages = [];
let currentId = "";
let viewToken = 0;
let view = AskView.idleState();
let streamNode = null;
messageInput.addEventListener("input", onInput);
messageInput.addEventListener("keydown", onKeyDown);
sendButton.addEventListener("click", onPrimaryClick);
continueButton.addEventListener("click", continueTurn);
document.querySelector(".new-chat-btn").addEventListener("click", startNewChat);
document.getElementById("clearChat").addEventListener("click", clearCurrent);
chatHistory.addEventListener("click", onHistoryClick);
const attachButton = document.getElementById("attachButton");
const fileInput = document.createElement("input");
fileInput.type = "file";
fileInput.hidden = true;
document.body.appendChild(fileInput);
attachButton.addEventListener("click", onAttach);
fileInput.addEventListener("change", onFileChosen);
syncButtons();
if (window.elderbrainSessionReady) {
  boot();
} else {
  document.addEventListener("elderbrain-session", boot);
}
function onInput() {
  messageInput.style.height = "auto";
  messageInput.style.height = messageInput.scrollHeight + "px";
  syncButtons();
}
function onKeyDown(event) {
  if (event.key !== "Enter" || event.shiftKey) {
    return;
  }
  event.preventDefault();
  if (!sendButton.disabled) {
    onPrimaryClick();
  }
}
function boot() {
  syncAttach();
  loadList().then(function () {
    if (!conversations.length) {
      showBlank();
      return;
    }
    openConversation(conversations[0].conversation_id);
  });
}
function loadList() {
  return readJson(CONVERSATIONS_PATH).then(function (payload) {
    const found = payload && payload.conversations;
    conversations = Array.isArray(found) ? found : [];
  }).catch(function () {
    conversations = [];
  });
}
function readJson(path) {
  return fetch(path, authInit("GET")).then(function (response) {
    if (!response.ok) {
      return null;
    }
    return response.json();
  });
}
function authInit(method, payload) {
  const headers = {"X-CSRF-Token": csrfToken()};
  const init = {method: method, credentials: "same-origin", headers: headers};
  if (!payload) {
    return init;
  }
  headers["Content-Type"] = "application/json";
  init.body = JSON.stringify(payload);
  return init;
}
function openConversation(id) {
  currentId = id;
  chatTitle.textContent = clipTitle(titleOf(id));
  dom.renderSidebar(conversations, currentId, clipTitle);
  const path = CONVERSATIONS_PATH + "/" + encodeURIComponent(id);
  return readJson(path).then(function (payload) {
    if (currentId === id && payload) {
      showOpened(payload);
    }
  }).catch(function () {
    if (currentId === id) {
      showUnsaved(OFFLINE_NOTICE);
    }
  });
}
function showOpened(payload) {
  const opened = AskView.viewFromConversation(payload);
  messages = opened.messages;
  view = opened;
  streamNode = null;
  dom.renderMessages(messages);
  if (opened.phase === AskView.PHASE_PAUSED && opened.bubble) {
    streamNode = dom.appendMessage(ASSISTANT_ROLE, opened.bubble, true, true);
  }
  typingIndicator.style.display = "none";
  syncButtons();
}
function titleOf(id) {
  const found = conversations.find(function (item) {
    return item.conversation_id === id;
  });
  return found && found.title ? found.title : UNTITLED;
}
function showBlank() {
  currentId = "";
  messages = [];
  view = AskView.idleState();
  streamNode = null;
  chatTitle.textContent = UNTITLED;
  typingIndicator.style.display = "none";
  dom.renderSidebar(conversations, currentId, clipTitle);
  dom.renderMessages(messages);
  syncButtons();
}
function onHistoryClick(event) {
  const item = event.target.closest(".chat-item");
  if (!item || item.dataset.id === currentId) {
    return;
  }
  leaveView();
  openConversation(item.dataset.id);
}
function startNewChat() {
  leaveView();
  messageInput.value = "";
  messageInput.style.height = "auto";
  showBlank();
}
function clearCurrent() {
  if (!currentId) {
    showBlank();
    return;
  }
  const id = currentId;
  viewToken += 1;
  stopStreamingView();
  const path = CONVERSATIONS_PATH + "/" + encodeURIComponent(id);
  fetch(path, authInit("DELETE")).then(function (response) {
    if (!response.ok) {
      showUnsaved(DELETE_FAILED);
      return;
    }
    conversations = conversations.filter(function (item) {
      return item.conversation_id !== id;
    });
    showBlank();
  }).catch(function () {
    showUnsaved(OFFLINE_NOTICE);
  });
}
function stopStreamingView() {
  if (view.phase !== AskView.PHASE_STREAMING) {
    return;
  }
  view = AskView.idleState();
  streamNode = null;
  typingIndicator.style.display = "none";
  syncButtons();
}
function leaveView() {
  viewToken += 1;
  view = AskView.idleState();
  streamNode = null;
  typingIndicator.style.display = "none";
  syncButtons();
}

function showUnsaved(text) {
  dom.removeUnsaved();
  streamNode = dom.appendMessage(ASSISTANT_ROLE, text, true, true);
}
function clipTitle(text) {
  const value = text || UNTITLED;
  if (value.length <= TITLE_LIMIT) {
    return value;
  }
  return value.slice(0, TITLE_LIMIT) + "…";
}
function csrfToken() {
  if (typeof window.elderbrainCsrf === "function") {
    return window.elderbrainCsrf();
  }
  return "";
}
const FILE_FAILED = "文件没有上传。";
const FILES_SUFFIX = "/files";
function syncAttach() {
  const signedIn = document.getElementById("loggedIn");
  attachButton.disabled = !signedIn || signedIn.hidden;
}
function onAttach() {
  if (attachButton.disabled) {
    return;
  }
  fileInput.click();
}
function onFileChosen() {
  const file = fileInput.files && fileInput.files[0];
  fileInput.value = "";
  if (!file) {
    return;
  }
  ensureConversation().then(function (id) {
    return uploadFile(id, file);
  }).catch(function () {
    showUnsaved(FILE_FAILED);
  });
}
function ensureConversation() {
  if (currentId) {
    return Promise.resolve(currentId);
  }
  return fetch(CONVERSATIONS_PATH, authInit("POST")).then(function (response) {
    if (!response.ok) {
      throw new Error(FILE_FAILED);
    }
    return response.json();
  }).then(function (payload) {
    currentId = payload.conversation_id;
    return loadList().then(function () {
      chatTitle.textContent = clipTitle(titleOf(currentId));
      dom.renderSidebar(conversations, currentId, clipTitle);
      return currentId;
    });
  });
}
function uploadFile(id, file) {
  const path = CONVERSATIONS_PATH + "/" + encodeURIComponent(id) + FILES_SUFFIX;
  return fetch(path, rawInit(file.name, file)).then(function (response) {
    if (!response.ok) {
      throw new Error(FILE_FAILED);
    }
    attachButton.title = file.name;
  });
}
function rawInit(filename, body) {
  return {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "X-CSRF-Token": csrfToken(),
      "X-Filename": encodeURIComponent(filename),
      "Content-Type": "application/octet-stream",
    },
    body: body,
  };
}

// 窄屏默认收起。宽度写死是因为媒体查询读不到 CSS 变量，须与样式表 768px 一致。
const NARROW_SCREEN_QUERY = "(max-width: 768px)";
const SIDEBAR_OPEN_CLASS = "sidebar-open";
const ARIA_EXPANDED = "aria-expanded";
const OPEN_STATE = "true";
const CLOSED_STATE = "false";
const ACCOUNT_FIELD_ID = "loginEmail";
const ACCOUNT_LOGOUT_ID = "logoutButton";
const SIGNED_OUT_ID = "loggedOut";
const sidebarToggle = document.getElementById("sidebarToggle");
const sidebarClose = document.getElementById("sidebarClose");
const sidebarBackdrop = document.getElementById("sidebarBackdrop");
const accountButton = document.getElementById("accountButton");
const accountPanel = document.getElementById("accountPanel");
const accountClose = document.getElementById("accountClose");
const narrowScreen = window.matchMedia(NARROW_SCREEN_QUERY);

function setSidebarOpen(open) {
  const visible = open && narrowScreen.matches;
  document.body.classList.toggle(SIDEBAR_OPEN_CLASS, visible);
  sidebarToggle.setAttribute(ARIA_EXPANDED, visible ? OPEN_STATE : CLOSED_STATE);
  const main = document.querySelector(".chat-container");
  if (main) {
    main.inert = visible;
  }
  if (visible) {
    sidebarClose.focus();
  }
}

function toggleSidebar() {
  const open = document.body.classList.contains(SIDEBAR_OPEN_CLASS);
  setSidebarOpen(!open);
}

function closeSidebar() {
  setSidebarOpen(false);
}

function focusAccountField() {
  const signedOut = !document.getElementById(SIGNED_OUT_ID).hidden;
  const targetId = signedOut ? ACCOUNT_FIELD_ID : ACCOUNT_LOGOUT_ID;
  document.getElementById(targetId).focus();
}

function openAccount() {
  if (accountPanel.open) {
    return;
  }
  accountPanel.showModal();
  accountButton.setAttribute(ARIA_EXPANDED, OPEN_STATE);
  focusAccountField();
}

function closeAccount() {
  if (!accountPanel.open) {
    return;
  }
  accountPanel.close();
}

function toggleAccount() {
  if (accountPanel.open) {
    closeAccount();
    return;
  }
  openAccount();
}

function onAccountClosed() {
  accountButton.setAttribute(ARIA_EXPANDED, CLOSED_STATE);
}

function onAccountBackdrop(event) {
  // 键盘激活按钮时点击坐标是原点，不能靠坐标判断是不是点在外面。
  if (event.target !== accountPanel) {
    return;
  }
  closeAccount();
}

function onShellKeyDown(event) {
  if (event.key !== "Escape" || accountPanel.open) {
    return;
  }
  closeSidebar();
}

sidebarToggle.addEventListener("click", toggleSidebar);
sidebarClose.addEventListener("click", closeSidebar);
sidebarBackdrop.addEventListener("click", closeSidebar);
accountButton.addEventListener("click", toggleAccount);
accountClose.addEventListener("click", closeAccount);
accountPanel.addEventListener("close", onAccountClosed);
accountPanel.addEventListener("click", onAccountBackdrop);
document.addEventListener("keydown", onShellKeyDown);
narrowScreen.addEventListener("change", closeSidebar);
