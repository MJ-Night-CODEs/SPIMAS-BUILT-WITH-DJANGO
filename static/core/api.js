"use strict";

// Connects pages to /api/v1/. The browser signs in with its normal session cookie and CSRF token,
// so no JWT is ever stored where a script could read it.
(() => {
  class ApiError extends Error {
    constructor(status, data) {
      const messages = {
        401: "Your session has ended. Sign in again to continue.",
        429: "Too many requests. Wait a minute and try again.",
      };
      const general = [data.detail, ...(data.non_field_errors || [])].filter(Boolean).join(" ");
      super(messages[status] || general || (status === 400 ? "Check the marked fields." : "Something went wrong. Try again."));
      this.fields = status === 400 ? data : {};
    }
  }

  async function api(form, method, path, body) {
    let response;
    try {
      response = await fetch(`/api/v1/${path}`, {
        method, credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-CSRFToken": form.elements.csrfmiddlewaretoken.value },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (_error) {
      throw new ApiError(0, { detail: "You are offline or the server cannot be reached." });
    }
    const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, data);
    return data;
  }

  const notice = (form) => form.querySelector("[data-api-error]");

  function clearErrors(form) {
    notice(form).hidden = true;
    form.querySelectorAll(".field.has-error").forEach((field) => field.classList.remove("has-error"));
    form.querySelectorAll(".errorlist").forEach((list) => list.remove());
  }

  function showErrors(form, error) {
    notice(form).textContent = error.message;
    notice(form).hidden = false;
    Object.entries(error.fields || {}).forEach(([name, messages]) => {
      const field = form.elements[name]?.closest?.(".field");
      if (!field) return;
      const list = document.createElement("ul");
      list.className = "errorlist";
      [messages].flat().forEach((message) => list.append(Object.assign(document.createElement("li"), { textContent: message })));
      field.classList.add("has-error");
      field.append(list);
    });
  }

  // Runs one request with the buttons disabled, and shows what went wrong.
  async function run(form, work) {
    const buttons = [...form.querySelectorAll("button")];
    clearErrors(form);
    buttons.forEach((button) => { button.disabled = true; });
    try {
      await work();
      return true;
    } catch (error) {
      showErrors(form, error);
      return false;
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  function saved(message) {
    const bar = document.getElementById("snackbar");
    bar.textContent = message;
    bar.classList.add("is-visible");
    window.setTimeout(() => bar.classList.remove("is-visible"), 4000);
  }

  const profileForm = document.querySelector("[data-api-profile]");
  if (profileForm) {
    const names = ["bio", "location", "birth_date"];
    let profileId = null;
    let loaded = false;
    const load = async () => {
      const { profile } = await api(profileForm, "GET", "me/");
      if (profile) {
        profileId = profile.id;
        names.forEach((name) => { profileForm.elements[name].value = profile[name] || ""; });
      }
      loaded = true;
    };
    run(profileForm, load);
    profileForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const values = Object.fromEntries(names.map((name) => [name, profileForm.elements[name].value]));
      values.birth_date = values.birth_date || null;
      const done = await run(profileForm, async () => {
        if (!loaded) { await load(); throw new Error("Your saved profile was loaded again. Check it, then save."); }
        const result = profileId === null
          ? await api(profileForm, "POST", "profiles/", values)
          : await api(profileForm, "PATCH", `profiles/${profileId}/`, values);
        profileId = result.id;
      });
      if (done) saved("Profile saved.");
    });
  }

  const reportForm = document.querySelector("[data-api-report]");
  if (reportForm) {
    reportForm.querySelector("[data-api-withdraw]").addEventListener("click", async () => {
      if (!window.confirm("Withdraw this report? You cannot undo this. The report stays on record as withdrawn.")) return;
      if (await run(reportForm, () => api(reportForm, "DELETE", `reports/${reportForm.dataset.apiReport}/`))) window.location.reload();
    });
  }
})();
