(() => {
  "use strict";

  const config = window.APP_CONFIG || {};
  const app = document.querySelector("#app");
  const cognito = window.AmazonCognitoIdentity;
  let pendingUsername = "";

  const esc = (value) => String(value ?? "").replace(/[&<>\"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#039;" }[char]));
  const route = () => window.location.hash.replace(/^#\/?/, "") || "dashboard";
  const go = (path) => { window.location.hash = path; };
  const pool = () => new cognito.CognitoUserPool({ UserPoolId: config.COGNITO_USER_POOL_ID, ClientId: config.COGNITO_APP_CLIENT_ID });
  const currentUser = () => pool().getCurrentUser();

  async function token() {
    const user = currentUser();
    if (!user) return null;
    return new Promise((resolve, reject) => user.getSession((error, session) => error ? reject(error) : resolve(session.isValid() ? session.getIdToken().getJwtToken() : null)));
  }

  async function api(path, options = {}) {
    const idToken = await token();
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (idToken) headers.Authorization = `Bearer ${idToken}`;
    const response = await fetch(`${config.API_BASE_URL}${path}`, { ...options, headers });
    if (response.status === 401) { currentUser()?.signOut(); go("login"); throw new Error("Your session has expired."); }
    if (!response.ok) throw new Error((await response.text()) || `Request failed (${response.status}).`);
    return response.status === 204 ? null : response.json();
  }

  function layout(content, active = "dashboard") {
    app.innerHTML = `<header class="portal-header"><div class="header-inner"><a class="brand" href="#dashboard">SMART LOGISTICS</a><nav class="nav"><a class="${active === "dashboard" ? "active" : ""}" href="#dashboard">Dashboard</a><a class="${active === "shipments" ? "active" : ""}" href="#shipments">My Shipments</a><span id="admin-nav"></span></nav><div class="user-menu"><span>${esc(currentUser()?.getUsername())}</span><button class="text-button" data-action="signout">Sign out</button></div></div></header><main class="main-content">${content}</main>`;
    app.querySelector("[data-action=signout]")?.addEventListener("click", () => { currentUser()?.signOut(); go("login"); });
    currentUser()?.getSession((error, session) => {
      const groups = session?.getIdToken().payload["cognito:groups"] || [];
      if (!error && groups.includes("Admin")) app.querySelector("#admin-nav").innerHTML = `<a class="${active === "admin" ? "active" : ""}" href="#admin">Admin View</a>`;
    });
  }

  function authView(mode = "login", message = "") {
    const signup = mode === "signup";
    app.innerHTML = `<div class="auth-layout"><section class="auth-intro"><div class="brand">SMART LOGISTICS</div><div class="intro-copy"><h1>Move smarter.<br>Deliver sooner.</h1><p>One clear view for every shipment, from pickup to proof of delivery.</p></div></section><section class="auth-panel"><div class="auth-card"><div class="eyebrow">Customer portal</div><h2>${signup ? "Create your account" : "Welcome back"}</h2><p>${signup ? "Start tracking your logistics operations." : "Sign in to manage your shipments."}</p><form id="auth-form"><label class="label" for="email">Email</label><input id="email" type="email" autocomplete="email" required><label class="label" for="password">Password</label><input id="password" type="password" minlength="8" autocomplete="${signup ? "new-password" : "current-password"}" required><button class="button full-width" type="submit">${signup ? "Create account" : "Sign in"}</button></form>${message ? `<p class="message">${esc(message)}</p>` : ""}<p class="auth-switch">${signup ? "Already have an account?" : "New to Smart Logistics?"} <button class="text-button" data-action="toggle-auth">${signup ? "Sign in" : "Create account"}</button></p></div></section></div>`;
    app.querySelector("#auth-form").addEventListener("submit", (event) => signup ? signUp(event) : signIn(event));
    app.querySelector("[data-action=toggle-auth]").addEventListener("click", () => authView(signup ? "login" : "signup"));
  }

  function signIn(event) {
    event.preventDefault();
    const username = app.querySelector("#email").value;
    const password = app.querySelector("#password").value;
    const user = new cognito.CognitoUser({ Username: username, Pool: pool() });
    user.authenticateUser(new cognito.AuthenticationDetails({ Username: username, Password: password }), { onSuccess: () => go("dashboard"), onFailure: (error) => authView("login", error.message) });
  }

  function signUp(event) {
    event.preventDefault();
    const username = app.querySelector("#email").value;
    const password = app.querySelector("#password").value;
    pool().signUp(username, password, [{ Name: "email", Value: username }], null, (error) => error ? authView("signup", error.message) : confirmView(username));
  }

  function confirmView(username) {
    pendingUsername = username;
    app.innerHTML = `<div class="auth-layout"><section class="auth-intro"><div class="brand">SMART LOGISTICS</div><div class="intro-copy"><h1>Almost<br>there.</h1><p>Enter the verification code sent to your email to activate your account.</p></div></section><section class="auth-panel"><div class="auth-card"><div class="eyebrow">Verify email</div><h2>Confirm account</h2><p>We sent a code to ${esc(username)}.</p><form id="confirm-form"><label class="label" for="code">Verification code</label><input id="code" inputmode="numeric" required><button class="button full-width" type="submit">Confirm account</button></form><p id="confirm-message"></p></div></section></div>`;
    app.querySelector("#confirm-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const user = new cognito.CognitoUser({ Username: pendingUsername, Pool: pool() });
      user.confirmRegistration(app.querySelector("#code").value, true, (error) => {
        const message = app.querySelector("#confirm-message");
        if (error) {
          message.className = "message";
          message.textContent = error.message;
          return;
        }
        authView("login", "Account confirmed. You can now sign in.");
      });
    });
  }

  async function dashboard() {
    layout(`<div class="eyebrow">Operations overview</div><h1 class="page-title">Good to see you.</h1><div class="section-grid"><section class="panel"><h2>Create shipment</h2><form id="shipment-form"><div class="form-grid"><div class="span-two"><label class="label" for="pickup">Pickup address</label><input id="pickup" required placeholder="Street, city, postal code"></div><div class="span-two"><label class="label" for="destination">Destination address</label><input id="destination" required placeholder="Street, city, postal code"></div><div><label class="label" for="packageType">Package type</label><select id="packageType"><option>Box</option><option>Pallet</option><option>Envelope</option><option>Crate</option></select></div></div><button class="button full-width" type="submit">Create shipment</button><p id="form-message"></p></form></section><aside class="panel stat"><div class="eyebrow">Your workspace</div><div id="shipment-count" class="stat-number">-</div><div class="stat-label">shipments in view</div><div class="notice">Every shipment is tracked from first scan to final delivery.</div></aside></div>`);
    app.querySelector("#shipment-form").addEventListener("submit", async (event) => { event.preventDefault(); const message = app.querySelector("#form-message"); try { await api("/shipments", { method: "POST", body: JSON.stringify({ pickupAddress: app.querySelector("#pickup").value, destinationAddress: app.querySelector("#destination").value, packageType: app.querySelector("#packageType").value }) }); message.className = "message success"; message.textContent = "Shipment created successfully."; event.target.reset(); } catch (error) { message.className = "message"; message.textContent = error.message; } });
    try { const shipments = await api("/shipments"); app.querySelector("#shipment-count").textContent = Array.isArray(shipments) ? shipments.length : (shipments.items || []).length; } catch { app.querySelector("#shipment-count").textContent = "0"; }
  }

  async function shipmentsView() {
    layout(`<div class="toolbar"><div><div class="eyebrow">Your logistics</div><h1 class="page-title">My shipments</h1></div><a class="button" href="#dashboard">Create shipment</a></div><div id="shipment-list" class="shipment-list"><div class="loading-state">Loading shipments...</div></div>`, "shipments");
    try { const result = await api("/shipments"); const shipments = Array.isArray(result) ? result : result.items || []; app.querySelector("#shipment-list").innerHTML = shipments.length ? shipments.map(shipmentRow).join("") : `<div class="empty-state">No shipments yet. Create your first shipment from the dashboard.</div>`; } catch (error) { app.querySelector("#shipment-list").innerHTML = `<div class="message">${esc(error.message)}</div>`; }
  }

  function shipmentRow(shipment) { return `<a class="shipment-row" href="#shipment/${encodeURIComponent(shipment.id)}"><div><div class="shipment-id">${esc(shipment.id)}</div><div class="shipment-route">${esc(shipment.pickupAddress)} &rarr; ${esc(shipment.destinationAddress)}</div></div><span class="badge">${esc(shipment.status || "Pending")}</span><span class="text-button">View</span></a>`; }

  async function detailView(id) {
    layout(`<a class="text-button" href="#shipments">&larr; Back to shipments</a><h1 class="page-title">Shipment detail</h1><div id="detail"><div class="loading-state">Loading shipment...</div></div>`, "shipments");
    try { const shipment = await api(`/shipments/${encodeURIComponent(id)}`); const events = shipment.events || shipment.eventHistory || []; app.querySelector("#detail").innerHTML = `<div class="detail-layout"><section class="panel"><div class="eyebrow">Shipment ${esc(shipment.id)}</div><h2>${esc(shipment.status || "Pending")}</h2><div class="detail-meta"><div class="meta-item"><small>Pickup</small>${esc(shipment.pickupAddress)}</div><div class="meta-item"><small>Destination</small>${esc(shipment.destinationAddress)}</div><div class="meta-item"><small>Package</small>${esc(shipment.packageType)}</div></div><div class="upload-zone"><h3>Shipment documents</h3><input id="document" type="file"><button class="button" id="upload">Upload document</button><p id="upload-message"></p></div></section><section class="panel"><h2>Status timeline</h2><ol class="timeline">${events.length ? events.map((event) => `<li><strong>${esc(event.status || event.type)}</strong><span>${esc(event.timestamp || event.createdAt || "")}</span>${event.description ? `<p>${esc(event.description)}</p>` : ""}</li>`).join("") : "<li>No events recorded yet.</li>"}</ol></section></div>`; app.querySelector("#upload").addEventListener("click", () => uploadDocument(id)); } catch (error) { app.querySelector("#detail").innerHTML = `<div class="message">${esc(error.message)}</div>`; }
  }

  async function uploadDocument(id) { const file = app.querySelector("#document").files[0]; const message = app.querySelector("#upload-message"); if (!file) { message.className = "message"; message.textContent = "Choose a file first."; return; } try { const result = await api(`/shipments/${encodeURIComponent(id)}/documents`, { method: "POST", body: JSON.stringify({ fileName: file.name, contentType: file.type }) }); const url = result.presignedUrl || result.url; const upload = await fetch(url, { method: "PUT", headers: { "Content-Type": file.type || "application/octet-stream" }, body: file }); if (!upload.ok) throw new Error("The document upload failed."); message.className = "message success"; message.textContent = "Document uploaded successfully."; } catch (error) { message.className = "message"; message.textContent = error.message; } }

  async function adminView() {
    const user = currentUser(); const session = await new Promise((resolve) => user.getSession((error, value) => resolve(error ? null : value))); const groups = session?.getIdToken().payload["cognito:groups"] || []; if (!groups.includes("Admin")) { layout(`<div class="panel"><div class="eyebrow">Restricted area</div><h1 class="page-title">Admin access required</h1><p>Your account is not a member of the Cognito Admin group.</p></div>`, "admin"); return; }
    layout(`<div class="eyebrow">Control center</div><h1 class="page-title">All shipments</h1><div id="admin-list" class="shipment-list"><div class="loading-state">Loading shipments...</div></div>`, "admin"); try { const result = await api("/shipments"); const shipments = Array.isArray(result) ? result : result.items || []; app.querySelector("#admin-list").innerHTML = shipments.length ? shipments.map((shipment) => `<div class="shipment-row"><div><div class="shipment-id">${esc(shipment.id)}</div><div class="shipment-route">${esc(shipment.pickupAddress)} &rarr; ${esc(shipment.destinationAddress)}</div></div><select data-id="${esc(shipment.id)}"><option ${shipment.status === "Pending" ? "selected" : ""}>Pending</option><option ${shipment.status === "In Transit" ? "selected" : ""}>In Transit</option><option ${shipment.status === "Delivered" ? "selected" : ""}>Delivered</option><option ${shipment.status === "Cancelled" ? "selected" : ""}>Cancelled</option></select></div>`).join("") : `<div class="empty-state">No shipments found.</div>`; app.querySelectorAll("select[data-id]").forEach((select) => select.addEventListener("change", async (event) => { try { await api(`/shipments/${encodeURIComponent(event.target.dataset.id)}/status`, { method: "PUT", body: JSON.stringify({ status: event.target.value }) }); } catch (error) { alert(error.message); } })); } catch (error) { app.querySelector("#admin-list").innerHTML = `<div class="message">${esc(error.message)}</div>`; }
  }

  async function render() { if (!config.COGNITO_USER_POOL_ID || !config.COGNITO_APP_CLIENT_ID || !cognito) { authView("login", "Add your Cognito settings to config.js before signing in."); return; } const user = currentUser(); if (!user) { authView(route() === "signup" ? "signup" : "login"); return; } const currentRoute = route(); if (currentRoute === "dashboard") return dashboard(); if (currentRoute === "shipments") return shipmentsView(); if (currentRoute.startsWith("shipment/")) return detailView(decodeURIComponent(currentRoute.split("/")[1])); if (currentRoute === "admin") return adminView(); go("dashboard"); }
  window.addEventListener("hashchange", render);
  render();
})();
