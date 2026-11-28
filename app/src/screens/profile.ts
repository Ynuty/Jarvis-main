/* ============================================================
   Профиль: имя и обращение, аватар, город и часовой пояс,
   смена PIN, вход по фразе, экспорт и «удалить все мои данные».
   ============================================================ */

import { api, setToken, shell } from "../api";
import { app } from "../state";
import { field, h, toast } from "../ui";

const ZONES: [string, string][] = [
  ["Europe/Kaliningrad", "Калининград"], ["Europe/Moscow", "Москва"], ["Europe/Samara", "Самара"],
  ["Asia/Yekaterinburg", "Екатеринбург"], ["Asia/Omsk", "Омск"], ["Asia/Novosibirsk", "Новосибирск"],
  ["Asia/Barnaul", "Барнаул"], ["Asia/Krasnoyarsk", "Красноярск"], ["Asia/Irkutsk", "Иркутск"],
  ["Asia/Yakutsk", "Якутск"], ["Asia/Vladivostok", "Владивосток"], ["Asia/Magadan", "Магадан"],
  ["Asia/Sakhalin", "Сахалин"], ["Asia/Kamchatka", "Камчатка"], ["Europe/Minsk", "Минск"],
  ["Europe/Kyiv", "Киев"], ["Asia/Almaty", "Алматы"], ["Asia/Tashkent", "Ташкент"],
  ["Asia/Tbilisi", "Тбилиси"], ["Asia/Yerevan", "Ереван"], ["Asia/Baku", "Баку"],
  ["Europe/London", "Лондон"], ["Europe/Berlin", "Берлин"], ["Europe/Paris", "Париж"],
  ["Europe/Istanbul", "Стамбул"], ["Asia/Dubai", "Дубай"], ["Asia/Shanghai", "Шанхай"],
  ["Asia/Tokyo", "Токио"], ["America/New_York", "Нью-Йорк"], ["America/Los_Angeles", "Лос-Анджелес"],
  ["UTC", "UTC"],
];

function zonePicker(current: string, onPick: (id: string) => void): HTMLElement {
  const known = ZONES.some(([id]) => id === current);
  const options: [string, string][] = known ? ZONES : [[current, current], ...ZONES];
  const labelOf = (id: string) => {
    const hit = options.find(([z]) => z === id);
    return hit ? `${hit[1]} — ${hit[0]}` : id;
  };
  const input = h("input", { class: "input", value: labelOf(current), autocomplete: "off" }) as HTMLInputElement;
  const list = h("ul", { class: "combo__list", hidden: true });
  let picked = current;
  const render = (q: string) => {
    const needle = q.trim().toLowerCase();
    const rows = options.filter(([id, title]) => !needle || id.toLowerCase().includes(needle) || title.toLowerCase().includes(needle));
    list.replaceChildren(...rows.map(([id, title]) => h("li", null, h("button", {
      type: "button", "aria-selected": id === picked ? "true" : "false", on: { click: () => choose(id, title) },
    }, `${title} — ${id}`))));
  };
  const choose = (id: string, title: string) => {
    picked = id;
    input.value = `${title} — ${id}`;
    list.hidden = true;
    onPick(id);
  };
  input.addEventListener("focus", () => { list.hidden = false; render(""); });
  input.addEventListener("input", () => { list.hidden = false; render(input.value); });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape") { list.hidden = true; input.value = labelOf(picked); } });
  const box = h("div", { class: "combo" }, input, list);
  document.addEventListener("pointerdown", (e) => {
    if (!box.contains(e.target as Node)) list.hidden = true;
  });
  return box;
}

export async function profileView(onLogout: () => void): Promise<HTMLElement> {
  const { settings: s } = await api("/api/settings");
  const put = (body: object) => api("/api/settings", { method: "PUT", body }).then(() => toast("Сохранено")).catch((e) => toast(e.message, true));

  const inp = (key: string, ph = "") => {
    const i = h("input", { class: "input", value: s[key] ?? "", placeholder: ph }) as HTMLInputElement;
    i.onchange = () => void put({ [key]: i.value.trim() });
    return i;
  };
  const avatar = h("input", { class: "input", maxlength: 2, value: s.avatar || "", placeholder: "🙂 или буквы" }) as HTMLInputElement;
  avatar.onchange = () => void put({ avatar: avatar.value.trim() });

  // смена PIN
  const oldS = h("input", { class: "input", type: "password" }) as HTMLInputElement;
  const newS = h("input", { class: "input", type: "password" }) as HTMLInputElement;
  const kind = h("select", { class: "input" }, h("option", { value: "pin" }, "PIN"), h("option", { value: "password" }, "Пароль")) as HTMLSelectElement;
  const phrase = h("input", { class: "input", placeholder: "например: «у лукоморья дуб зелёный»" }) as HTMLInputElement;
  const expPass = h("input", { class: "input", type: "password", placeholder: "пароль архива, от 6 символов" }) as HTMLInputElement;
  const wipePass = h("input", { class: "input", type: "password", placeholder: "ваш PIN или пароль" }) as HTMLInputElement;

  return h("div", { class: "page" },
    h("div", { class: "page__head" }, h("h1", { class: "page__title" }, "Профиль"), h("p", { class: "page__note" }, app.profile?.name)),
    h("div", { class: "cols" },
      h("div", { class: "card bracket" }, h("h3", null, "Вы"),
        field("Как обращаться", inp("address_as", "сэр")), field("Аватар", avatar),
        field("Город (для погоды)", inp("city", "Москва")),
        field("Часовой пояс", zonePicker(s.timezone || "Europe/Moscow", (id) => void put({ timezone: id })),
          "Время, дата и задачи считаются в этом поясе. Летнее время учитывается само.")),
      h("div", { class: "card" }, h("h3", null, "Вход"),
        field("Текущий PIN или пароль", oldS), field("Новый", newS), field("Тип", kind),
        h("button", { class: "btn", type: "button", on: { click: async () => {
          try { await api("/api/me/secret", { body: { old: oldS.value, new: newS.value, kind: kind.value } }); toast("Изменено"); oldS.value = newS.value = ""; }
          catch (e: any) { toast(e.message, true); }
        } } }, "Сменить"),
        field("Вход по голосовой фразе (необязательно)", phrase, "Хранится только хеш фразы. Это удобство, а не защита: фразу могут подслушать."),
        h("button", { class: "btn btn--ghost", type: "button", on: { click: async () => {
          await api("/api/me/voice-phrase", { body: { phrase: phrase.value } }); toast(phrase.value ? "Фраза сохранена" : "Вход по фразе выключен");
        } } }, "Сохранить фразу")),
      h("div", { class: "card" }, h("h3", null, "Экспорт и удаление"),
        h("p", { class: "muted" }, "Экспорт — один зашифрованный файл (scrypt + AES-GCM): память, задачи, заметки, история, документы, настройки. Пароли почты в архив не попадают."),
        field("Пароль архива", expPass),
        h("button", { class: "btn", type: "button", on: { click: async () => {
          try {
            const data = await api<ArrayBuffer>("/api/me/export", { body: { password: expPass.value }, raw: true });
            const name = `jarvis-${app.profile?.name}.jarvis`;
            if (shell) { if (await shell.saveFile(name, data)) toast("Сохранено"); }
            else { const a = h("a", { href: URL.createObjectURL(new Blob([data])), download: name }); a.click(); }
          } catch (e: any) { toast(e.message, true); }
        } } }, "Экспортировать"),
        h("p", { class: "muted" }, "«Удалить все мои данные» стирает профиль, память, историю, журнал, документы и пароли почты из хранилища Windows. Отменить нельзя."),
        field("Подтвердите PIN или паролем", wipePass),
        h("button", { class: "btn btn--danger", type: "button", on: { click: async () => {
          if (!confirm("Удалить профиль и все данные без возможности восстановления?")) return;
          try { await api("/api/me/wipe", { body: { secret: wipePass.value } }); setToken(""); onLogout(); }
          catch (e: any) { toast(e.message, true); }
        } } }, "Удалить все мои данные"),
        h("button", { class: "btn btn--ghost", type: "button", on: { click: async () => { await api("/api/logout", { body: {} }); setToken(""); onLogout(); } } }, "Выйти из профиля"))));
}
