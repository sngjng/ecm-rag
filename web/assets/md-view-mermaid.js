(() => {
  const libraryPath = "/assets/vendor/mermaid-11.17.2.min.js";
  const diagramLimit = 32;
  const textLimit = 20000;
  const iframeSource = /^data:text\/html;charset=UTF-8;base64,([A-Za-z0-9+/=]+)$/i;
  let library;

  function loadMermaid() {
    library ??= new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = libraryPath;
      script.addEventListener("load", resolve, { once: true });
      script.addEventListener("error", reject, { once: true });
      document.head.append(script);
    }).then(() => {
      window.mermaid.initialize({
        startOnLoad: false, securityLevel: "sandbox", suppressErrorRendering: true,
        htmlLabels: false, maxTextSize: textLimit, maxEdges: 400,
      });
      return window.mermaid;
    });
    return library;
  }

  function canRender(source) {
    // 문서는 스타일·렌더러 설정이나 외부 자원을 추가할 수 없다. 일반 줄바꿈 표시는 허용한다.
    const markup = source.replace(/<br\s*\/?>/gi, "");
    return source.length > 0 && source.length <= textLimit && !/^---(?:\s|$)/.test(source)
      && !/%%\s*\{|<\s*[a-z/!]|url\s*\(|@import|!\[[^\]]*\]\s*\(|(?:^|[,{])\s*(?:img|image)\s*:|^\s*(?:click|link)\s/m.test(markup.toLowerCase());
  }

  function buildFrame(rendered, index) {
    const wrapper = document.createElement("template");
    wrapper.innerHTML = rendered.svg;
    const source = wrapper.content.querySelector("iframe")?.getAttribute("src")?.match(iframeSource);
    if (!source) return null;
    const body = new TextDecoder().decode(Uint8Array.from(atob(source[1]), (character) => character.charCodeAt(0)));
    const markup = document.createElement("template");
    markup.innerHTML = body;
    const svg = markup.content.querySelector("svg");
    if (!svg) return null;
    for (const link of svg.querySelectorAll("a")) {
      link.removeAttribute("href");
      link.removeAttribute("xlink:href");
    }
    const frame = document.createElement("iframe");
    frame.className = "markdown-diagram__frame";
    frame.title = `Mermaid 다이어그램 ${index + 1}`;
    frame.setAttribute("sandbox", "");
    frame.referrerPolicy = "no-referrer";
    const [, , width, height] = (svg.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
    if (width > 0 && height > 0 && Number.isFinite(width) && Number.isFinite(height)) {
      frame.style.aspectRatio = `${width} / ${height}`;
    } else {
      frame.style.height = "400px";
    }
    frame.srcdoc = `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
      <style>body { margin: 0; text-align: center } svg { height: auto; max-width: 100% }</style>${svg.outerHTML}`;
    return frame;
  }

  window.renderMarkdownDiagrams = async (content) => {
    const blocks = [...content.querySelectorAll("pre > code.language-mermaid")].slice(0, diagramLimit);
    for (const [index, block] of blocks.entries()) {
      const definition = block.textContent.trim();
      if (!canRender(definition)) continue;
      const renderId = `md-mermaid-${Math.random().toString(36).slice(2)}-${index}`;
      try {
        const mermaid = await loadMermaid();
        const rendered = await mermaid.render(renderId, definition);
        const frame = buildFrame(rendered, index);
        if (!frame || !content.contains(block)) continue;
        const source = document.createElement("details");
        source.className = "markdown-diagram__source";
        const label = document.createElement("summary");
        label.textContent = "다이어그램 원본 보기";
        const figure = document.createElement("figure");
        figure.className = "markdown-diagram";
        const pre = block.parentElement;
        pre.replaceWith(figure);
        source.append(label, pre);
        figure.append(frame, source);
      } catch {
        document.getElementById(`i${renderId}`)?.remove();
        // 파싱 오류나 라이브러리 로드 실패 시에는 기존 코드 블록을 유지한다.
      }
    }
  };
})();
