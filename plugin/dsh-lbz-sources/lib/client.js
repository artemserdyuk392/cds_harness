// Клиентская часть: команда «/источники» в меню «/» (всплывающий выбор, три строки: lbz, iad, domains).
// Строка показывает состояние («вкл»/«выкл»); выбор строки переключает источник и закрывает окно (окно dsh закрывается после выбора).
// Формат – как у клиентских бандлов dsh (window.__ModuleLoader__.load, CJS-обёртка); без сборки.
window.__ModuleLoader__.load({
	id: "dsh-lbz-sources",
	factory: (require) => {
		var module = { exports: {} };
		var exports = module.exports;
		Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
		const inject = ["commandUi"];
		const URL_PATH = "/api/lbz/sources";
		async function call(init, signal) {
			const res = await fetch(URL_PATH, Object.assign({ credentials: "same-origin", signal }, init));
			if (!res.ok) throw new Error("lbz-sources: HTTP " + res.status);
			return res.json();
		}
		function apply(ctx) {
			ctx.effect(() => ctx.commandUi.register({
				name: "источники",
				label: () => "Источники поиска",
				description: () => "Включить или выключить источники: ЛБЗ, IAD, остальные домены",
				available: () => true,
				ui: {
					kind: "popupSelect",
					searchLabels: () => ({ placeholder: "Источник", empty: "Нет источников", noResults: "Не найдено" }),
					options: async (_session, signal) => {
						const state = await call({}, signal);
						return state.sources.map((s) => ({
							id: s.source,
							label: s.title,
							badge: s.enabled ? "вкл" : "выкл",
							detail: s.enabled ? "включён: нажмите, чтобы выключить" : "выключен: нажмите, чтобы включить",
							active: false,
							_enabled: s.enabled,
						}));
					},
					onSelect: async (option) => {
						const state = await call({}, undefined);
						const on = new Set(state.sources.filter((s) => s.enabled).map((s) => s.source));
						if (on.has(option.id)) on.delete(option.id); else on.add(option.id);
						await call({ method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ sources: [...on] }) }, undefined);
					},
				},
			}), "dsh-lbz-sources: /источники");
		}
		exports.apply = apply;
		exports.inject = inject;
		return module.exports;
	}
});
