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
document.getElementById("preview-desktop").addEventListener("click", async () => {
    if (!form.elements.archive.reportValidity()) return;
    const version = ++revision;
    const data = new FormData(form);
    data.set("action", "desktop_preview");
    confirmation.hidden = true;
    form.elements.confirmed.checked = false;
    summary.textContent = "대화를 확인하고 있습니다.";
    try {
        const response = await fetch(window.location.pathname, {method: "POST", body: data});
        if (!response.ok) {
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            throw new Error(page.querySelector("main p")?.textContent || "파일과 연결된 대화를 확인하세요.");
        }
        const result = await response.json();
        if (version !== revision) return;
        summary.textContent = [result.name, (data.get("start") || "처음") + " ~ " + (data.get("end") || "현재"),
            result.selected + "건", data.has("attachments") ? "첨부 포함" : "본문만",
            "누락 첨부 " + result.missing + "건"].join(" · ");
        confirmation.hidden = false;
    } catch (error) {
        if (version === revision) summary.textContent = error.message;
    }
});
