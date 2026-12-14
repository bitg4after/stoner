const notice = document.getElementById("report-status");
const ko = navigator.language.startsWith("ko");
const frame = document.querySelector("iframe");

function token() {
  for (const key of ["localStorage", "sessionStorage"]) {
    try {
      const value = window[key].getItem("stoner-top-token");
      if (value) return value;
    } catch {
      // This storage may be disabled.
    }
  }
}

async function loadReport() {
  const auth = token();
  if (!auth) throw new Error();
  const id = location.pathname.split("/").at(-1);
  const kind = id.startsWith("receipt-") ? "receipt" : "weekly";
  const response = await fetch(`/api/report/${kind}/${id}.html`, {headers: {"X-Stoner-Token": auth}});
  if (!response.ok) throw new Error();
  frame.srcdoc = await response.text();
  frame.hidden = false;
  notice.hidden = true;
}

// The report's "stoner" wordmark asks to go home. Only this frame may ask, and only for the fixed dashboard path.
window.addEventListener("message", event => {
  if (event.source === frame.contentWindow && event.data === "stoner:home") location.assign("/");
});

notice.textContent = ko ? "리포트 불러오는 중…" : "Loading report…";
loadReport().catch(() => {
  notice.textContent = ko ? "리포트를 열 수 없음. Stoner 탭에서 다시 열어 주세요." : "Could not open the report. Try again from the Stoner tab.";
});
