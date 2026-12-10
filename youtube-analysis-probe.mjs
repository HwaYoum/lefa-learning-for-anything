import { readFileSync } from "node:fs";
import { parseArgs } from "node:util";

const gateway = "https://factchat-cloud.mindlogic.ai/v1/gateway";
const google = "https://generativelanguage.googleapis.com";
const providers = new Set(["hai-native", "hai-openai", "google"]);
const youtubeHosts = new Set(["youtube.com", "www.youtube.com", "m.youtube.com"]);
const defaultModel = "gemini-3.5-flash-lite";
const probePrompts = JSON.parse(readFileSync(new URL("./src/prompts.json", import.meta.url), "utf8")).youtube_probe;

function normalizeYouTubeUrl(input) {
  const invalid = () => new Error("YOUTUBE_VIDEO_URL에 공개 YouTube 영상의 HTTPS 주소를 입력하세요.");
  let url;
  try {
    url = new URL(input);
  } catch {
    throw invalid();
  }

  if (url.protocol !== "https:" || url.port || url.username || url.password) throw invalid();

  let videoId;
  if (url.hostname === "youtu.be") {
    videoId = url.pathname.split("/")[1];
  } else if (youtubeHosts.has(url.hostname)) {
    if (url.pathname === "/watch") {
      videoId = url.searchParams.get("v");
    } else {
      videoId = url.pathname.match(/^\/(?:shorts|live)\/([^/]+)\/?$/)?.[1];
    }
  }

  if (!/^[\w-]{11}$/.test(videoId ?? "")) throw invalid();
  return "https://www.youtube.com/watch?v=" + videoId;
}

function makeRequest(provider, model, videoUrl, prompt, key) {
  if (provider === "hai-openai") {
    return {
      url: gateway + "/chat/completions/",
      headers: { Authorization: "Bearer " + key },
      body: {
        model,
        messages: [{
          role: "user",
          content: [
            { type: "video_url", video_url: { url: videoUrl } },
            { type: "text", text: prompt }
          ]
        }],
        max_tokens: 2048
      }
    };
  }

  const baseUrl = provider === "google" ? google : gateway + "/gemini";
  return {
    url: baseUrl + "/v1beta/models/" + model + ":generateContent",
    headers: { "x-goog-api-key": key },
    body: {
      contents: [{
        role: "user",
        parts: [
          { fileData: { fileUri: videoUrl, mimeType: "video/mp4" } },
          { text: prompt }
        ]
      }],
      generationConfig: { maxOutputTokens: 2048 }
    }
  };
}

function readAnswer(provider, data) {
  if (provider === "hai-openai") {
    const choice = data.choices?.[0];
    return { answer: choice?.message?.content, reason: choice?.finish_reason, usage: data.usage };
  }

  const candidate = data.candidates?.[0];
  const parts = candidate?.content?.parts;
  const answer = Array.isArray(parts)
    ? parts.filter((part) => !part?.thought && typeof part?.text === "string").map((part) => part.text).join("\n")
    : "";
  return {
    answer,
    reason: candidate?.finishReason ?? data.promptFeedback?.blockReason,
    usage: data.usageMetadata
  };
}

export async function probeYouTubeAnalysis({
  provider = "hai-native",
  env = process.env,
  fetchImpl = fetch
} = {}) {
  if (!providers.has(provider)) throw new Error("--provider는 hai-native, hai-openai, google 중 하나여야 합니다.");

  const keyName = provider === "google" ? "GEMINI_API_KEY" : "HAI_GPT_API_KEY";
  const key = env[keyName]?.trim();
  if (!key) throw new Error(".env에 " + keyName + " 값을 입력하세요.");

  const model = env.GEMINI_MODEL?.trim() || defaultModel;
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(model)) {
    throw new Error("GEMINI_MODEL에는 모델 ID를 입력하세요.");
  }

  const videoUrl = normalizeYouTubeUrl(env.YOUTUBE_VIDEO_URL);
  const question = env.YOUTUBE_PROBE_QUESTION?.trim() || probePrompts.default_question;
  const prompt = probePrompts.instructions + "\n\n" + question;
  const expectedText = env.YOUTUBE_EXPECTED_TEXT?.trim();
  const request = makeRequest(provider, model, videoUrl, prompt, key);
  const redact = (value) => value.replaceAll(key, "[비공개]");

  let response;
  let data;
  try {
    response = await fetchImpl(request.url, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...request.headers },
      body: JSON.stringify(request.body),
      redirect: "error",
      signal: AbortSignal.timeout(120_000)
    });
    data = await response.json().catch((error) => {
      if (error instanceof SyntaxError) return null;
      throw error;
    });
  } catch (error) {
    if (error.name === "TimeoutError") throw new Error("120초 안에 영상 분석 응답을 받지 못했습니다.");
    throw error;
  }

  if (!response.ok) {
    const detail = data?.error?.message ?? data?.message;
    const description = typeof detail === "string" ? " · " + redact(detail).slice(0, 1200) : "";
    throw new Error("HTTP " + response.status + description);
  }
  if (!data || typeof data !== "object") throw new Error("API 응답에서 JSON을 읽을 수 없습니다.");

  const { answer, reason, usage } = readAnswer(provider, data);
  if (typeof answer !== "string" || !answer.trim()) {
    const detail = typeof reason === "string" ? " (" + redact(reason) + ")" : "";
    throw new Error("API가 답변 텍스트를 반환하지 않았습니다." + detail);
  }

  const verification = expectedText
    ? (answer.normalize("NFKC").toLowerCase().includes(expectedText.normalize("NFKC").toLowerCase()) ? "matched" : "unmatched")
    : "manual";

  return {
    provider,
    model,
    answer: redact(answer.trim()),
    verification,
    finishReason: typeof reason === "string" ? redact(reason) : null,
    usage: usage ? JSON.parse(redact(JSON.stringify(usage))) : null
  };
}

async function main() {
  const { values } = parseArgs({
    options: {
      provider: { type: "string", default: "hai-native" },
      help: { type: "boolean", short: "h" }
    }
  });

  if (values.help) {
    console.log("사용법  node --env-file=.env youtube-analysis-probe.mjs [--provider hai-native|hai-openai|google]");
    return;
  }

  const result = await probeYouTubeAnalysis({ provider: values.provider });
  console.log(result.provider + " · " + result.model);
  console.log(result.answer);

  if (result.finishReason) console.log("종료 사유 · " + result.finishReason);
  if (result.usage) console.log("토큰 사용량 · " + JSON.stringify(result.usage));

  const verdict = {
    matched: "응답에서 예상 문구를 확인했습니다.",
    unmatched: "응답에 예상 문구가 없습니다. 실제 영상과 비교하세요.",
    manual: "응답을 받았습니다. 영상 내용과 타임스탬프를 직접 비교하세요."
  };
  console.log(verdict[result.verification]);
  if (result.verification === "unmatched") process.exitCode = 1;
}

if (import.meta.main) {
  try {
    await main();
  } catch (error) {
    const activeKeys = [process.env.HAI_GPT_API_KEY?.trim(), process.env.GEMINI_API_KEY?.trim()].filter(Boolean);
    let message = error.message;
    for (const key of activeKeys) message = message.replaceAll(key, "[비공개]");
    console.error("영상 분석 테스트 중단 · " + message);
    process.exitCode = 1;
  }
}
