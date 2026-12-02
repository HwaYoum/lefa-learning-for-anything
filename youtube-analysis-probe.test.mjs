import assert from "node:assert/strict";
import test from "node:test";
import { probeYouTubeAnalysis } from "./youtube-analysis-probe.mjs";

const publicVideo = "https://www.youtube.com/watch?v=RpnSfbXThI0";
const env = {
  HAI_GPT_API_KEY: "fake-hai-key",
  GEMINI_API_KEY: "fake-google-key",
  GEMINI_MODEL: "gemini-3.5-flash-lite",
  YOUTUBE_VIDEO_URL: "https://youtu.be/RpnSfbXThI0?t=12",
  YOUTUBE_PROBE_QUESTION: "What text is on the screen at 00:10?",
  YOUTUBE_EXPECTED_TEXT: "PIUM-7319"
};

const geminiResponse = {
  candidates: [{
    content: { role: "model", parts: [{ text: "Internal reasoning", thought: true }, { text: "PIUM-7319" }] },
    finishReason: "STOP",
    index: 0
  }],
  usageMetadata: { promptTokenCount: 1020, candidatesTokenCount: 9, totalTokenCount: 1029 },
  modelVersion: "gemini-3.5-flash-lite"
};
const openaiResponse = {
  id: "chatcmpl-probe",
  object: "chat.completion",
  created: 0,
  model: "gemini-3.5-flash-lite",
  choices: [{ index: 0, finish_reason: "stop", message: { role: "assistant", content: "PIUM-7319" } }],
  usage: { prompt_tokens: 1020, completion_tokens: 9, total_tokens: 1029 }
};

test("HAI native sends the URL as a video part and verifies a detail supplied only locally", async () => {
  const result = await probeYouTubeAnalysis({
    env,
    fetchImpl: async (url, options) => {
      assert.equal(url, "https://factchat-cloud.mindlogic.ai/v1/gateway/gemini/v1beta/models/gemini-3.5-flash-lite:generateContent");
      assert.equal(options.method, "POST");
      assert.equal(new Headers(options.headers).get("x-goog-api-key"), "fake-hai-key");
      assert.equal(options.redirect, "error");
      const parts = JSON.parse(options.body).contents[0].parts;
      assert.deepEqual(parts[0].fileData, { fileUri: publicVideo, mimeType: "video/mp4" });
      assert.match(parts[1].text, /screen at 00:10/);
      assert.ok(!options.body.includes("PIUM-7319"));
      return Response.json(geminiResponse);
    }
  });
  assert.equal(result.answer, "PIUM-7319");
  assert.equal(result.verification, "matched");
  assert.equal(result.usage.totalTokenCount, 1029);
});

test("HAI OpenAI compatibility sends video_url content and reads chat choices", async () => {
  const result = await probeYouTubeAnalysis({
    provider: "hai-openai",
    env,
    fetchImpl: async (url, options) => {
      assert.equal(url, "https://factchat-cloud.mindlogic.ai/v1/gateway/chat/completions/");
      assert.equal(new Headers(options.headers).get("authorization"), "Bearer fake-hai-key");
      const payload = JSON.parse(options.body);
      assert.equal(payload.model, "gemini-3.5-flash-lite");
      assert.deepEqual(payload.messages[0].content[0], { type: "video_url", video_url: { url: publicVideo } });
      return Response.json(openaiResponse);
    }
  });
  assert.equal(result.verification, "matched");
  assert.equal(result.usage.total_tokens, 1029);
});

test("Google control sends the same Gemini input using the separate Google key", async () => {
  const result = await probeYouTubeAnalysis({
    provider: "google",
    env: { ...env, YOUTUBE_EXPECTED_TEXT: "" },
    fetchImpl: async (url, options) => {
      assert.equal(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent");
      assert.equal(new Headers(options.headers).get("x-goog-api-key"), "fake-google-key");
      assert.deepEqual(JSON.parse(options.body).contents[0].parts[0].fileData, {
        fileUri: publicVideo,
        mimeType: "video/mp4"
      });
      return Response.json(geminiResponse);
    }
  });
  assert.equal(result.verification, "manual");
  assert.equal(result.answer, "PIUM-7319");
});

test("a non-YouTube URL is rejected before calling a provider", async () => {
  let called = false;
  await assert.rejects(probeYouTubeAnalysis({
    env: { ...env, YOUTUBE_VIDEO_URL: "https://www.youtube.com.example.org/watch?v=RpnSfbXThI0" },
    fetchImpl: async () => { called = true; }
  }), /YOUTUBE_VIDEO_URL/);
  assert.equal(called, false);
});

test("a missing HAI key prevents an authenticated request", async () => {
  let called = false;
  await assert.rejects(probeYouTubeAnalysis({
    env: { YOUTUBE_VIDEO_URL: publicVideo },
    fetchImpl: async () => { called = true; }
  }), /HAI_GPT_API_KEY/);
  assert.equal(called, false);
});

test("a provider error preserves the HTTP status without exposing the API key", async () => {
  await assert.rejects(probeYouTubeAnalysis({
    env,
    fetchImpl: async () => Response.json({ error: { message: "Unsupported video input for fake-hai-key" } }, { status: 400 })
  }), (error) => {
    assert.match(error.message, /HTTP 400/);
    assert.match(error.message, /Unsupported video input/);
    assert.ok(!error.message.includes("fake-hai-key"));
    return true;
  });
});

test("a successful HTTP response containing only reasoning is not accepted as an answer", async () => {
  await assert.rejects(probeYouTubeAnalysis({
    env,
    fetchImpl: async () => Response.json({
      candidates: [{ content: { role: "model", parts: [{ text: "Thought", thought: true }] }, finishReason: "MAX_TOKENS" }]
    })
  }), /MAX_TOKENS/);
});

test("an answer missing the expected detail is distinguished from a verified result", async () => {
  const result = await probeYouTubeAnalysis({
    provider: "hai-openai",
    env,
    fetchImpl: async () => Response.json({
      ...openaiResponse,
      choices: [{ index: 0, finish_reason: "stop", message: { role: "assistant", content: "I cannot access the video." } }]
    })
  });
  assert.equal(result.verification, "unmatched");
});

