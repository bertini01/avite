const ALARM_NAME = "avite-browser-bridge-poll";
const POLL_INTERVAL_MINUTES = 0.5;
const MAX_PAGE_TEXT = 12000;

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: POLL_INTERVAL_MINUTES });
});

chrome.runtime.onStartup.addListener(() => poll());
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME) poll();
});
chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "avite-config-saved") {
    poll().then(() => sendResponse({ ok: true }));
    return true;
  }
  if (message?.type === "avite-share-current-tab") {
    shareCurrentTab().then(sendResponse);
    return true;
  }
});

async function configuration() {
  const { endpoint, token } = await chrome.storage.local.get(["endpoint", "token"]);
  if (!endpoint || !token) return null;
  return { endpoint: endpoint.replace(/\/+$/, ""), token };
}

async function poll() {
  const config = await configuration();
  if (!config) return;
  try {
    const response = await fetch(`${config.endpoint}/v1/next`, {
      headers: { Authorization: `Bearer ${config.token}` },
      cache: "no-store"
    });
    if (!response.ok) throw new Error(`Avite bridge returned HTTP ${response.status}.`);
    await chrome.storage.local.set({ bridgeStatus: "connected", lastPoll: Date.now() });
    if (response.status === 204) return;
    const job = await response.json();
    const result = await handleJob(job);
    const completion = await fetch(`${config.endpoint}/v1/complete`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${config.token}`,
        "Content-Type": "application/json"
      },
      body: JSON.stringify({ id: job.id, result })
    });
    if (!completion.ok) {
      throw new Error(`Avite rejected the browser result (HTTP ${completion.status}).`);
    }
  } catch (error) {
    await chrome.storage.local.set({
      bridgeStatus: `unavailable: ${String(error.message || error)}`,
      lastPoll: Date.now()
    });
  }
}

async function handleJob(job) {
  try {
    if (job.action === "open_provider") {
      const { url } = job.payload || {};
      if (!isProviderUrl(url)) throw new Error("Avite requested an unsupported website.");
      const tab = await chrome.tabs.create({ url, active: true });
      return { opened: true, title: "Provider opened in Edge", tab_id: tab.id };
    }
    if (job.action === "read_active_tab") {
      return await readSharedTab();
    }
    throw new Error("Avite requested an unsupported browser action.");
  } catch (error) {
    return { error: String(error.message || error) };
  }
}

function isProviderUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      ["calendar.google.com", "track.toggl.com", "www.notion.so"].includes(url.hostname);
  } catch {
    return false;
  }
}

async function shareCurrentTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const tabUrl = tab?.url ? new URL(tab.url) : null;
  if (!tab?.id || (!isSupportedProviderPage(tab.url) && !isSignInPage(tabUrl))) {
    await chrome.storage.session.remove("sharedTabId");
    const shareStatus = "Open Google Calendar, Toggl Track, or Notion before sharing a tab.";
    await chrome.storage.local.set({ shareStatus });
    return { shareStatus };
  }
  await chrome.storage.session.set({ sharedTabId: tab.id });
  const shareStatus = `Shared ${new URL(tab.url).hostname} with Avite.`;
  await chrome.storage.local.set({ shareStatus });
  return { shareStatus };
}

async function readSharedTab() {
  const { sharedTabId } = await chrome.storage.session.get("sharedTabId");
  if (!sharedTabId) throw new Error("No tab is shared. Select the provider tab and click the Avite extension.");
  const tab = await chrome.tabs.get(sharedTabId);
  const url = new URL(tab.url);
  if (isSignInPage(url)) {
    throw new Error("This provider needs you to sign in. Sign in in Edge, then share the provider tab again.");
  }
  if (!isSupportedProviderPage(tab.url)) {
    await chrome.storage.session.remove("sharedTabId");
    throw new Error("The shared tab is no longer on a supported provider page. Share it again.");
  }
  const [injected] = await chrome.scripting.executeScript({
    target: { tabId: sharedTabId },
    func: () => ({
      title: document.title,
      text: document.body?.innerText || ""
    })
  });
  return {
    title: injected.result.title,
    url: tab.url,
    text: injected.result.text.slice(0, MAX_PAGE_TEXT),
    truncated: injected.result.text.length > MAX_PAGE_TEXT
  };
}

function isSupportedProviderPage(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      ["calendar.google.com", "track.toggl.com", "www.notion.so"].includes(url.hostname);
  } catch {
    return false;
  }
}

function isSignInPage(url) {
  return Boolean(url && (
    url.hostname === "accounts.google.com" ||
    /\/(login|log-in|signin|sign-in|auth)(\/|$)/i.test(url.pathname)
  ));
}
