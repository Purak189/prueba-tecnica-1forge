const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(
  /\/+$/,
  ""
);

async function request(path, options = {}) {
  const response = await fetch(`${API_URL}${path}`, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail || `Error ${response.status}`);
    throw new Error(detail);
  }
  return data;
}

export const api = {
  getHealth: () => request("/"),
  getLines: () => request("/api/lines/"),
  seedLines: () => request("/api/lines/seed/", { method: "POST" }),
  getLineMessages: (lineName) =>
    request(`/api/lines/${encodeURIComponent(lineName)}/messages/`),
  getCampaigns: () => request("/api/campaigns/"),
  createCampaign: (payload) =>
    request("/api/campaigns/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  importContactsCsv: (file, campaignId) => {
    const formData = new FormData();
    formData.append("file", file);
    if (campaignId) {
      formData.append("campaign_id", String(campaignId));
    }
    return request("/api/contacts/import/", {
      method: "POST",
      body: formData,
    });
  },
  dispatchCampaign: (campaignId) =>
    request(`/api/campaigns/${campaignId}/dispatch/`, { method: "POST" }),
  getCampaignMetrics: (campaignId) =>
    request(`/campaigns/${campaignId}/metrics`),
  sendInboundWebhook: (payload) =>
    request("/webhook/inbound", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
};
