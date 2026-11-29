"use strict";
const form = document.querySelector("[data-news-form]");
if (form) {
  form.addEventListener("submit", (event) => {
    const error = form.querySelector("[data-form-error]");
    if (!form.elements.news.value.trim()) {
      event.preventDefault();
      error.hidden = false;
      form.elements.news.focus();
    } else {
      error.hidden = true;
      form.querySelector("button[type=submit]").disabled = true;
    }
  });
}
const statusNode = document.querySelector("[data-poll-url]");
if (statusNode) {
  async function poll() {
    try {
      const response = await fetch(statusNode.dataset.pollUrl, {credentials: "same-origin", cache: "no-store"});
      if (response.status === 401) {
        window.location.assign("/formats/login");
        return;
      }
      if (response.ok) {
        const job = await response.json();
        if (job.status !== statusNode.dataset.initialStatus) {
          window.location.reload();
          return;
        }
      }
    } catch (_) { /* A lost connection never cancels a saved job. */ }
    window.setTimeout(poll, 1500);
  }
  window.setTimeout(poll, 1500);
}
