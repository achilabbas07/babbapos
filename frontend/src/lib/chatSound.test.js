import {
  CHAT_SOUND_MIN_INTERVAL_MS,
  CHAT_SOUND_STORAGE_KEY,
  createChatAlerter,
  readChatSoundEnabled,
  writeChatSoundEnabled,
} from "./chatSound";

const makeStorage = (initial = {}) => {
  const data = { ...initial };
  return {
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v); },
    data,
  };
};

describe("preferensi suara chat", () => {
  it("aktif secara default", () => {
    expect(readChatSoundEnabled(makeStorage())).toBe(true);
  });

  it("menyimpan & membaca preferensi", () => {
    const store = makeStorage();
    writeChatSoundEnabled(false, store);
    expect(store.data[CHAT_SOUND_STORAGE_KEY]).toBe("0");
    expect(readChatSoundEnabled(store)).toBe(false);
    writeChatSoundEnabled(true, store);
    expect(readChatSoundEnabled(store)).toBe(true);
  });
});

describe("pembunyian notifikasi (throttle)", () => {
  const makeFakeContext = () => {
    const tones = [];
    return {
      tones,
      state: "running",
      currentTime: 0,
      resume: () => Promise.resolve(),
      createOscillator: () => ({
        type: "sine",
        frequency: { value: 0 },
        connect: () => {},
        start: () => {},
        stop: () => {},
      }),
      createGain: () => ({
        gain: { setValueAtTime: () => {}, exponentialRampToValueAtTime: () => {} },
        connect: () => {},
      }),
      destination: {},
    };
  };

  it("berbunyi sekali lalu dijeda minimal 2,5 detik", () => {
    let clock = CHAT_SOUND_MIN_INTERVAL_MS + 1;
    const alerter = createChatAlerter({ createContext: makeFakeContext, now: () => clock });
    expect(alerter.play()).toBe(true);
    expect(alerter.play()).toBe(false); // masih dalam jeda
    clock += CHAT_SOUND_MIN_INTERVAL_MS + 1;
    expect(alerter.play()).toBe(true);
  });

  it("tidak berbunyi bila audio tidak tersedia", () => {
    const alerter = createChatAlerter({ createContext: () => null, now: () => 0 });
    expect(alerter.play()).toBe(false);
  });

  it("prime() membuka audio pada gestur pertama", () => {
    const alerter = createChatAlerter({ createContext: makeFakeContext, now: () => 0 });
    expect(alerter.isUnlocked()).toBe(false);
    expect(alerter.prime()).toBe(true);
    expect(alerter.isUnlocked()).toBe(true);
  });
});
