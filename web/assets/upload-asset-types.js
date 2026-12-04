async function loadUploadAssetTypes(...selects) {
  const response = await fetch("/api/v1/ingestion/asset-types", { credentials: "same-origin" });
  if (response.status === 401) window.location.replace("/login");
  if (!response.ok) throw new Error("자산 유형 목록을 불러오지 못했습니다. 화면을 새로고침해 주세요.");

  const { items } = await response.json();
  for (const select of selects) {
    const previous = select.value;
    select.replaceChildren(...items.map(({ label, code }) => new Option(label, code)));
    if (items.some(({ code }) => code === previous)) select.value = previous;
    select.disabled = items.length === 0;
  }
  if (!items.length) throw new Error("사용할 수 있는 자산 유형이 없습니다. 관리자에게 문의해 주세요.");
  return new Map(items.map((item) => [item.code, item]));
}
