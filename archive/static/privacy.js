const form = document.getElementById("privacy");
const levels = JSON.parse(form.dataset.presets);
const level = form.elements.level;
level.addEventListener("change", () => {
    const preset = levels[level.value];
    if (!preset) return;
    for (const [type, rule] of Object.entries(preset)) {
        form.elements[type + "_enabled"].checked = rule.enabled;
        form.elements[type + "_store"].value = rule.store;
        form.elements[type + "_ai"].value = rule.ai;
    }
});
form.querySelector("tbody").addEventListener("change", () => { level.value = "custom"; });
const preview = document.getElementById("privacy-preview");
form.addEventListener("submit", async (event) => {
    const button = event.submitter;
    if (button?.value !== "preview") return;
    event.preventDefault();
    const data = new FormData(form);
    data.set("action", "preview");
    button.disabled = true;
    preview.textContent = "검사 중…";
    try {
        const response = await fetch(form.getAttribute("action"), {
            method: "POST", body: data, headers: {Accept: "application/json"}, cache: "no-store"
        });
        if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) {
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            throw new Error(page.querySelector("[data-error-detail]")?.textContent
                || page.querySelector("main h1")?.textContent
                || "설정과 로그인 상태를 확인하세요.");
        }
        const {results} = await response.json();
        const output = document.createDocumentFragment();
        function line(tag, text) {
            const element = document.createElement(tag);
            element.textContent = text;
            output.append(element);
        }
        line("h2", "미리보기");
        results.forEach(([value, matches], index) => {
            line("h3", index === 0 ? "NAS 저장 결과" : "AI 분석 입력");
            line("p", value === null ? "자료 전체 제외" : value || "(빈 내용)");
            if (matches.length) line("small", "탐지 유형 · " + matches.join(", "));
        });
        preview.replaceChildren(output);
    } catch (error) {
        preview.textContent = "미리보기 실패 · " + error.message;
    } finally {
        button.disabled = false;
    }
});
