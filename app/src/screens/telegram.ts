/** Telegram Desktop: используется текущее окно, отдельной авторизации нет. */
import { api } from "../api";
import { h } from "../ui";

export async function telegramSettings(): Promise<HTMLElement> {
  const { settings } = await api("/api/settings");
  const error = h("p", { class: "error", role: "alert" });
  const dry = h("input", { type: "checkbox", checked: settings.telegram_dry_run });
  dry.onchange = async () => {
    dry.disabled = true; error.textContent = "";
    try { await api("/api/settings", { method: "PUT", body: { telegram_dry_run: dry.checked } }); }
    catch (e: any) { dry.checked = !dry.checked; error.textContent = e.message || "Не удалось сохранить настройку."; }
    finally { dry.disabled = false; }
  };
  return h("div", { class: "card" },
    h("h3", null, "Telegram"),
    h("p", null, "Уже открытый Telegram Desktop"),
    h("p", { class: "muted" }, "Откройте Telegram и выберите нужный аккаунт в самом Telegram. Jarvis использует это окно: API-ключи, телефон и отдельный вход не нужны."),
    h("p", { class: "muted" }, "Назовите получателя и текст. Jarvis подготовит черновик, зачитает его и попросит подтверждение. Подтверждайте голосом, оставляя Telegram на переднем плане. Смена окна или чата остановит отправку."),
    h("p", { class: "muted" }, "Нужен доступный интерфейс Telegram на русском или английском. Если элементы окна нельзя проверить, Jarvis объяснит причину остановки."),
    h("label", { class: "check" }, dry, "Dry-run: тестировать без подключения и отправки"),
    h("p", { class: "muted" }, "Тестовые чаты: Макс, Дима, два Саши, группа Математика и канал Новости. В dry-run сеть и Telegram Desktop не используются."), error);
}
