async function refresh() {
  const values = await chrome.storage.local.get(["endpoint", "bridgeStatus", "shareStatus"]);
  document.querySelector("#status").textContent = values.endpoint
    ? `Bridge: ${values.bridgeStatus || "waiting for Avite"}`
    : "Not configured. Set up the bridge in Avite first.";
  document.querySelector("#share-status").textContent = values.shareStatus || "";
}

document.querySelector("#share").addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) return;
  const result = await chrome.runtime.sendMessage({ type: "avite-share-current-tab" });
  if (result?.shareStatus) {
    document.querySelector("#share-status").textContent = result.shareStatus;
  }
  await refresh();
});

refresh();
