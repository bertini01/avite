const endpointInput = document.querySelector("#endpoint");
const tokenInput = document.querySelector("#token");
const status = document.querySelector("#status");

chrome.storage.local.get(["endpoint", "token"]).then((values) => {
  endpointInput.value = values.endpoint || "";
  tokenInput.value = values.token || "";
});

document.querySelector("#save").addEventListener("click", async () => {
  const endpoint = endpointInput.value.trim().replace(/\/+$/, "");
  const token = tokenInput.value.trim();
  if (endpoint !== "http://127.0.0.1:8765" || !token) {
    status.textContent = "Use the exact local endpoint and token printed by Avite.";
    return;
  }
  await chrome.storage.local.set({ endpoint, token });
  await chrome.runtime.sendMessage({ type: "avite-config-saved" });
  status.textContent = "Saved. Avite can now request an explicitly shared provider tab.";
});
