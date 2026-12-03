const policyForm = document.getElementById("model-policy");
const fields = policyForm.elements;
const roleDescription = document.getElementById("role-description");
const routerModel = document.getElementById("router-model");
const routerProvider = document.getElementById("router-provider");
const openaiModel = document.getElementById("openai-model");
const modelList = openaiModel.querySelector("select");
const statusText = openaiModel.querySelector("small");
const retry = openaiModel.querySelector("button");
const save = policyForm.querySelector(".actions button");
let models;
let revision = 0;

async function showGateway() {
    const current = ++revision;
    const direct = fields.gateway.value === "openai";
    routerModel.hidden = routerProvider.hidden = direct;
    routerModel.querySelector("input").disabled = fields.provider.disabled = direct;
    openaiModel.hidden = !direct;
    modelList.disabled = !direct;
    save.disabled = false;
    if (!direct) return;

    const selectedRole = fields.role.selectedOptions[0].dataset;
    save.disabled = true;
    retry.hidden = true;
    modelList.replaceChildren(new Option("모델을 선택하세요", ""));
    statusText.textContent = "모델 목록을 불러오는 중입니다.";
    try {
        if (!models) {
            const response = await fetch(policyForm.dataset.modelsUrl, {headers: {Accept: "application/json"}});
            const result = await response.json();
            if (current !== revision) return;
            if (!response.ok || !Array.isArray(result.models)) {
                throw new Error(result.error || "모델 목록을 불러오지 못했습니다.");
            }
            models = result.models;
        }
        for (const id of models) modelList.add(new Option(id, id));
        const previous = selectedRole.gateway === "openai" && selectedRole.model;
        if (previous && models.includes(previous)) modelList.value = previous;
        statusText.textContent = previous && !modelList.value
            ? "기존 모델이 목록에 없습니다. 사용할 모델을 선택하세요."
            : "선택한 역할을 지원하는 모델을 지정하세요.";
        save.disabled = false;
    } catch (error) {
        if (current !== revision) return;
        statusText.textContent = error instanceof SyntaxError || error instanceof TypeError
            ? "모델 목록을 불러오지 못했습니다. 로그인과 연결 상태를 확인하세요." : error.message;
        retry.hidden = false;
    }
}

function showRole() {
    const selected = fields.role.selectedOptions[0].dataset;
    roleDescription.textContent = selected.description;
    fields.gateway.value = selected.gateway || policyForm.dataset.defaultGateway;
    routerModel.querySelector("input").value = selected.gateway === "openrouter" ? selected.model : "";
    fields.provider.value = selected.gateway === "openrouter" ? selected.provider : "";
    fields.monthly.value = selected.monthly || "";
    fields.bound.value = selected.bound || "";
    showGateway();
}

fields.role.addEventListener("change", showRole);
fields.gateway.addEventListener("change", showGateway);
retry.addEventListener("click", showGateway);
showRole();

for (const keyAction of document.querySelectorAll("select[name=key_action]")) {
    const keyInput = keyAction.form.elements.key;
    function showKeyInput() {
        const replace = keyAction.value === "replace";
        keyInput.closest("label").hidden = keyInput.disabled = !replace;
        keyInput.required = replace;
    }
    keyAction.addEventListener("change", showKeyInput);
    showKeyInput();
}
