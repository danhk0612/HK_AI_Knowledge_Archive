const form = document.getElementById("desktop-import");
const summary = document.getElementById("desktop-summary");
const confirmation = document.getElementById("desktop-confirm");
let revision = 0;
form.addEventListener("change", event => {
    if (event.target.name === "confirmed") return;
    revision++;
    confirmation.hidden = true;
    form.elements.confirmed.checked = false;
    summary.textContent = "";
});
async function importRequest(data) {
    let response;
    try {
        response = await fetch(window.location.pathname, {
            method: "POST", body: data, headers: {Accept: "application/json"}
        });
    } catch {
        throw new Error("서버와 연결이 끊겼습니다. 다시 실행하기 전에 가져오기 상태를 확인하세요.");
    }
    if (!response.ok) {
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const details = page.querySelector("main h1") ? Array.from(page.querySelectorAll("main h1, main p:not(.meta)"))
            .filter(node => !node.querySelector("a")).map(node => node.textContent).join(" · ") : "";
        const fallback = response.status === 413 ? "서버가 업로드 용량을 초과한 파일을 거절했습니다."
            : "서버 응답을 받지 못했습니다. 다시 실행하기 전에 가져오기 상태를 확인하세요.";
        throw new Error(details || fallback + " (HTTP " + response.status + ")");
    }
    if (!response.headers.get("content-type")?.includes("application/json"))
        throw new Error("요청 결과를 확인할 수 없습니다. 관리자 로그인과 가져오기 상태를 확인하세요.");
    return response.json();
}
document.getElementById("preview-desktop").addEventListener("click", async () => {
    if (!form.elements.archive.reportValidity()) return;
    const version = ++revision;
    const data = new FormData(form);
    data.set("action", "desktop_preview");
    confirmation.hidden = true;
    form.elements.confirmed.checked = false;
    summary.textContent = "대화를 확인하고 있습니다.";
    try {
        const result = await importRequest(data);
        if (version !== revision) return;
        summary.textContent = [result.name, (data.get("start") || "처음") + " ~ " + (data.get("end") || "현재"),
            result.selected + "건", data.has("attachments") ? "첨부 포함" : "본문만",
            "누락 첨부 " + result.missing + "건"].join(" · ");
        confirmation.hidden = false;
    } catch (error) {
        if (version === revision) summary.textContent = error.message;
    }
});

form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = confirmation.querySelector("button");
    if (button.disabled) return;
    button.disabled = true;
    summary.textContent = "가져오기를 접수하고 있습니다.";
    try {
        const result = await importRequest(new FormData(form));
        // A same-page fragment alone does not reload the result from the server.
        const next = new URL(result.next, location.href);
        if (next.pathname === location.pathname && next.search === location.search) {
            history.replaceState(null, "", next);
            location.reload();
        } else {
            location.assign(next);
        }
    } catch (error) {
        summary.textContent = error.message;
        button.disabled = false;
    }
});
