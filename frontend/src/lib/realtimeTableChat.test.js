import {
  TABLE_CHAT_ACTIVE_POLL_MS,
  TABLE_CHAT_FALLBACK_POLL_MS,
  TABLE_CHAT_REALTIME_CHANNEL,
  nextFallbackPollMs,
  subscribeToTableChatRealtime,
} from "./realtimeTableChat";

// Klien tiruan yang mencatat SETIAP binding `on(...)` (karena kita memasang dua
// binding: `chat_sessions` + `chat_messages`).
const makeClient = () => {
  const bindings = [];
  const subscribeCallbacks = [];
  const channel = {
    on: jest.fn((type, filter, handler) => {
      bindings.push({ type, filter, handler });
      return channel;
    }),
    subscribe: jest.fn((cb) => {
      subscribeCallbacks.push(cb);
      return channel;
    }),
  };
  return {
    channel: jest.fn(() => channel),
    removeChannel: jest.fn(() => Promise.resolve("ok")),
    channelRef: channel,
    bindings,
    subscribeCallbacks,
  };
};

// Klien "ketat" yang meniru Supabase: `channel(topic)` MEMAKAI ULANG channel
// untuk topik identik dan `.on()` melempar bila dipanggil setelah `subscribe()`.
const makeStrictClient = () => {
  const channels = new Map();
  const created = [];
  const make = (topic) => {
    const state = { joined: false };
    const channel = {
      topic,
      state,
      on: jest.fn((type) => {
        if (state.joined) {
          throw new Error(`cannot add \`${type}\` callbacks for realtime:${topic} after \`subscribe()\`.`);
        }
        return channel;
      }),
      subscribe: jest.fn(() => {
        state.joined = true;
        return channel;
      }),
    };
    return channel;
  };
  return {
    channel: jest.fn((topic) => {
      if (channels.has(topic)) return channels.get(topic);
      const ch = make(topic);
      channels.set(topic, ch);
      created.push(ch);
      return ch;
    }),
    removeChannel: jest.fn((ch) => Promise.resolve().then(() => channels.delete(ch.topic))),
    created,
    channels,
  };
};

const bindingFor = (client, table) => client.bindings.find((b) => b.filter.table === table);

describe("subscribeToTableChatRealtime", () => {
  it("berlangganan chat_sessions DAN chat_messages dengan topik unik", () => {
    const client = makeClient();
    subscribeToTableChatRealtime(() => {}, { client });

    expect(client.channel).toHaveBeenCalledTimes(1);
    expect(client.channel.mock.calls[0][0].startsWith(TABLE_CHAT_REALTIME_CHANNEL)).toBe(true);
    expect(client.bindings).toHaveLength(2);
    expect(bindingFor(client, "chat_sessions").filter).toEqual({
      event: "*",
      schema: "public",
      table: "chat_sessions",
    });
    expect(bindingFor(client, "chat_messages").filter).toEqual({
      event: "*",
      schema: "public",
      table: "chat_messages",
    });
  });

  it("memasang semua binding SEBELUM memanggil subscribe()", () => {
    const client = makeClient();
    subscribeToTableChatRealtime(() => {}, { client });

    const subscribeOrder = client.channelRef.subscribe.mock.invocationCallOrder[0];
    client.channelRef.on.mock.invocationCallOrder.forEach((order) => {
      expect(order).toBeLessThan(subscribeOrder);
    });
  });

  it("meneruskan konteks { table, eventType, payload } ke onChange", () => {
    const client = makeClient();
    const onChange = jest.fn();
    subscribeToTableChatRealtime(onChange, { client });

    const sessionPayload = { eventType: "INSERT", new: { id: "s1" } };
    const messagePayload = { eventType: "INSERT", new: { id: "m1" } };
    bindingFor(client, "chat_sessions").handler(sessionPayload);
    bindingFor(client, "chat_messages").handler(messagePayload);

    expect(onChange).toHaveBeenNthCalledWith(1, {
      table: "chat_sessions",
      eventType: "INSERT",
      payload: sessionPayload,
    });
    expect(onChange).toHaveBeenNthCalledWith(2, {
      table: "chat_messages",
      eventType: "INSERT",
      payload: messagePayload,
    });
  });

  it("tidak memakai filter tabel saat sessionId tidak diberikan", () => {
    const client = makeClient();
    subscribeToTableChatRealtime(() => {}, { client });

    expect(bindingFor(client, "chat_sessions").filter.filter).toBeUndefined();
    expect(bindingFor(client, "chat_messages").filter.filter).toBeUndefined();
  });

  it("memfilter ke sesi tertentu saat sessionId diberikan (halaman pelanggan)", () => {
    const client = makeClient();
    subscribeToTableChatRealtime(() => {}, { client, sessionId: "sess-9" });

    expect(bindingFor(client, "chat_sessions").filter.filter).toBe("id=eq.sess-9");
    expect(bindingFor(client, "chat_messages").filter.filter).toBe("sessionId=eq.sess-9");
  });

  it("melaporkan status subscribed dan error", () => {
    const client = makeClient();
    const onStatus = jest.fn();
    subscribeToTableChatRealtime(() => {}, { client, onStatus });

    client.subscribeCallbacks.forEach((cb) => cb("SUBSCRIBED"));
    expect(onStatus).toHaveBeenCalledWith("subscribed");

    const errorClient = makeClient();
    const errorStatus = jest.fn();
    subscribeToTableChatRealtime(() => {}, { client: errorClient, onStatus: errorStatus });
    errorClient.subscribeCallbacks.forEach((cb) => cb("CHANNEL_ERROR", new Error("boom")));
    expect(errorStatus).toHaveBeenCalledWith("error", expect.any(Error));
  });

  it("melaporkan unavailable bila Supabase tidak dikonfigurasi", () => {
    const onStatus = jest.fn();
    const unsubscribe = subscribeToTableChatRealtime(() => {}, { client: null, onStatus });
    expect(onStatus).toHaveBeenCalledWith("unavailable");
    expect(typeof unsubscribe).toBe("function");
    expect(() => unsubscribe()).not.toThrow();
  });

  it("unsubscribe menutup channel dan idempoten", () => {
    const client = makeClient();
    const unsubscribe = subscribeToTableChatRealtime(() => {}, { client });
    unsubscribe();
    unsubscribe();
    expect(client.removeChannel).toHaveBeenCalledTimes(1);
  });

  it("tidak melempar saat langganan ulang sebelum cleanup async selesai (StrictMode)", () => {
    const client = makeStrictClient();

    const unsubscribe = subscribeToTableChatRealtime(() => {}, { client });
    unsubscribe(); // penghapusan channel belum selesai (async)

    expect(() => subscribeToTableChatRealtime(() => {}, { client })).not.toThrow();
    expect(client.created).toHaveLength(2);
    expect(client.created[0].topic).not.toBe(client.created[1].topic);
  });
});

describe("nextFallbackPollMs", () => {
  it("rapat (aktif) saat realtime bermasalah & tab terlihat", () => {
    expect(nextFallbackPollMs({ realtimeHealthy: false, visible: true })).toBe(TABLE_CHAT_ACTIVE_POLL_MS);
  });

  it("santai saat realtime sehat", () => {
    expect(nextFallbackPollMs({ realtimeHealthy: true, visible: true })).toBe(TABLE_CHAT_FALLBACK_POLL_MS);
  });

  it("santai saat tab disembunyikan", () => {
    expect(nextFallbackPollMs({ realtimeHealthy: false, visible: false })).toBe(TABLE_CHAT_FALLBACK_POLL_MS);
  });

  it("default aman (rapat) bila state tidak diberikan", () => {
    expect(nextFallbackPollMs()).toBe(TABLE_CHAT_ACTIVE_POLL_MS);
  });
});
