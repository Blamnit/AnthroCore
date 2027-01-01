#include "MenuFrameworkUI.h"

#include "RacePicker.h"
#include "RaceRegistry.h"
#include "RuntimeController.h"

#include <Windows.h>

namespace AnthroCore
{
	namespace
	{
		struct ImVec2
		{
			float x{ 0.0f };
			float y{ 0.0f };
		};

		// Minimal cimgui flags matching F4SEMenuFramework's bundled ImGui ABI
		constexpr int kImGuiTableFlags_Resizable = 1 << 0;
		constexpr int kImGuiTableFlags_RowBg = 1 << 6;
		constexpr int kImGuiTableFlags_BordersInnerH = 1 << 7;
		constexpr int kImGuiTableFlags_BordersOuterH = 1 << 8;
		constexpr int kImGuiTableFlags_BordersInnerV = 1 << 9;
		constexpr int kImGuiTableFlags_BordersOuterV = 1 << 10;
		constexpr int kImGuiTableFlags_Borders =
			kImGuiTableFlags_BordersInnerH | kImGuiTableFlags_BordersOuterH |
			kImGuiTableFlags_BordersInnerV | kImGuiTableFlags_BordersOuterV;
		constexpr int kImGuiTableFlags_ScrollY = 1 << 25;
		constexpr int kImGuiTableColumnFlags_WidthStretch = 1 << 3;
		constexpr int kImGuiTableColumnFlags_WidthFixed = 1 << 4;

		struct FrameworkAPI
		{
			using RenderFn = void(__stdcall*)();

			void (*AddSectionItem)(const char*, RenderFn){ nullptr };
			void (*CloseMenu)(){ nullptr };

			void (*TextUnformatted)(const char*, const char*){ nullptr };
			void (*TextDisabled)(const char*, ...){ nullptr };
			void (*TextWrapped)(const char*, ...){ nullptr };
			void (*Separator)(){ nullptr };
			void (*SeparatorText)(const char*){ nullptr };
			void (*Spacing)(){ nullptr };
			void (*SameLine)(float, float){ nullptr };
			bool (*Checkbox)(const char*, bool*){ nullptr };
			bool (*Button)(const char*, ImVec2){ nullptr };
			bool (*BeginTable)(const char*, int, int, ImVec2, float){ nullptr };
			void (*EndTable)(){ nullptr };
			void (*TableSetupColumn)(const char*, int, float, std::uint32_t){ nullptr };
			void (*TableHeadersRow)(){ nullptr };
			void (*TableNextRow)(int, float){ nullptr };
			bool (*TableNextColumn)(){ nullptr };
			bool (*IsItemHovered)(int){ nullptr };
			void (*SetTooltip)(const char*, ...){ nullptr };

			bool loaded{ false };
		};

		FrameworkAPI g_api{};
		std::string g_statusBanner;

		struct CompatFinding
		{
			bool highSeverity{ true }; // true = confirmed missing from Race[]/FormList; false = direct HumanRace property warning
			std::string plugin;
			std::string source;
			std::string detail;
		};

		std::vector<CompatFinding> g_compatFindings;
		bool g_compatScanned{ false };
		bool g_compatScannedScripts{ false };
		std::string g_compatBanner;

		bool IsBethesdaBasePlugin(std::string_view a_plugin)
		{
			std::string low;
			low.reserve(a_plugin.size());
			for (unsigned char c : a_plugin) {
				low.push_back(static_cast<char>(std::tolower(c)));
			}
			return low == "fallout4.esm" ||
				   low == "dlcrobot.esm" ||
				   low == "dlcworkshop01.esm" ||
				   low == "dlccoast.esm" ||
				   low == "dlcworkshop02.esm" ||
				   low == "dlcworkshop03.esm" ||
				   low == "dlcnukaworld.esm";
		}

		void RunCompatibilityAudit(bool a_scanScripts)
		{
			g_compatFindings.clear();
			g_compatScanned = true;
			g_compatScannedScripts = a_scanScripts;
			g_compatBanner.clear();

			const auto& reg = RaceRegistry::GetSingleton();
			const RE::TESRace* humanRace = reg.GetHumanRace();
			const std::size_t totalCustom = reg.GetRaceCount();
			if (!humanRace || totalCustom == 0) {
				return;
			}

			auto* dh = RE::TESDataHandler::GetSingleton();
			if (!dh) {
				return;
			}

			// 1. Scan non-Bethesda BGSListForm (FormList) race allowlists containing HumanRace
			for (const auto* flst : dh->GetFormArray<RE::BGSListForm>()) {
				if (!flst || flst->arrayOfForms.empty()) {
					continue;
				}
				const auto* file = flst->GetFile(0);
				if (!file || !file->filename[0] || IsBethesdaBasePlugin(file->filename)) {
					continue;
				}

				bool hasHuman = false;
				std::size_t raceCount = 0;
				std::unordered_set<std::uint32_t> coveredCustom;
				for (const auto* form : flst->arrayOfForms) {
					if (!form || form->GetFormType() != RE::ENUM_FORM_ID::kRACE) {
						continue;
					}
					++raceCount;
					const auto* r = static_cast<const RE::TESRace*>(form);
					if (r == humanRace) {
						hasHuman = true;
					} else if (reg.FindRace(r) != nullptr) {
						coveredCustom.insert(r->formID);
					}
				}

				// Only flag FormLists that are predominantly race lists containing HumanRace
				if (hasHuman && raceCount * 2 >= flst->arrayOfForms.size() && coveredCustom.size() < totalCustom) {
					const char* edid = flst->GetFormEditorID();
					std::string src = (edid && edid[0])
						? fmt::format("FormList: {}", edid)
						: fmt::format("FormList: 0x{:08X}", flst->formID);
					const std::size_t missing = totalCustom - coveredCustom.size();
					g_compatFindings.push_back({
						true,
						file->filename,
						std::move(src),
						fmt::format("Contains HumanRace, missing {}/{} anthro races", missing, totalCustom)
					});
				}
			}

			// 2. Scan live bound Papyrus Quest scripts for hardcoded Race[] / HumanRace properties
			if (a_scanScripts) {
				auto* gameVM = RE::GameVM::GetSingleton();
				auto vm = gameVM ? gameVM->GetVM() : nullptr;
				auto* ivm = vm ? static_cast<RE::BSScript::Internal::VirtualMachine*>(vm.get()) : nullptr;
				if (ivm) {
					auto& policy = ivm->GetObjectHandlePolicy();
					const auto emptyHandle = policy.EmptyHandle();
					const auto questTypeID = static_cast<std::uint32_t>(RE::ENUM_FORM_ID::kQUST);
					const auto raceTypeID = static_cast<std::uint32_t>(RE::ENUM_FORM_ID::kRACE);

					// Snapshot bound Quest script objects while briefly holding attachedScriptsLock
					struct QuestScriptRef
					{
						std::string pluginName;
						RE::BSTSmartPointer<RE::BSScript::Object> obj;
					};
					std::vector<QuestScriptRef> questScripts;
					{
						RE::BSAutoLock lk(ivm->attachedScriptsLock);
						for (const auto* quest : dh->GetFormArray<RE::TESQuest>()) {
							if (!quest) {
								continue;
							}
							const auto* file = quest->GetFile(0);
							if (!file || !file->filename[0] || IsBethesdaBasePlugin(file->filename)) {
								continue;
							}
							const std::size_t handle = policy.GetHandleForObject(questTypeID, quest);
							if (handle == emptyHandle) {
								continue;
							}
							auto it = ivm->attachedScripts.find(handle);
							if (it == ivm->attachedScripts.end()) {
								continue;
							}
							for (const auto& attached : it->second) {
								if (auto* rawObj = attached.get(); rawObj && rawObj->IsValid()) {
									questScripts.push_back({ file->filename, RE::BSTSmartPointer<RE::BSScript::Object>(rawObj) });
								}
							}
						}
					}

					std::unordered_set<std::string> seenKeys;
					for (const auto& qs : questScripts) {
						const auto* a_obj = qs.obj.get();
						if (!a_obj || !a_obj->IsValid()) {
							continue;
						}
						const auto* ti = a_obj->GetTypeInfo();
						if (!ti || !ti->IsLinked()) {
							continue;
						}
						const char* scriptName = ti->GetName();
						if (!scriptName || !scriptName[0]) {
							continue;
						}

						const auto* props = ti->GetPropertyIter();
						const std::uint32_t propCount = ti->GetNumProperties();
						if (!props || propCount == 0) {
							continue;
						}

						for (std::uint32_t i = 0; i < propCount; ++i) {
							const auto& propName = props[i].name;
							if (propName.empty()) {
								continue;
							}
							const RE::BSScript::Variable* var = a_obj->GetProperty(propName);
							if (!var) {
								continue;
							}

							if (var->is<RE::BSScript::Array>()) {
								auto arr = RE::BSScript::get<RE::BSScript::Array>(*var);
								if (!arr || arr->empty()) {
									continue;
								}
								bool hasHuman = false;
								std::unordered_set<std::uint32_t> coveredCustom;
								for (const auto& el : *arr) {
									if (!el.is<RE::BSScript::Object>()) {
										continue;
									}
									auto elObj = RE::BSScript::get<RE::BSScript::Object>(el);
									if (!elObj || !elObj->IsValid()) {
										continue;
									}
									const std::size_t elHandle = elObj->handle;
									if (elHandle == emptyHandle || !policy.HandleIsType(raceTypeID, elHandle)) {
										continue;
									}
									const auto* r = static_cast<const RE::TESRace*>(policy.GetObjectForHandle(raceTypeID, elHandle));
									if (!r) {
										continue;
									}
									if (r == humanRace) {
										hasHuman = true;
									} else if (reg.FindRace(r) != nullptr) {
										coveredCustom.insert(r->formID);
									}
								}
								if (hasHuman && coveredCustom.size() < totalCustom) {
									std::string src = fmt::format("{}.{}", scriptName, propName.c_str());
									std::string dedupKey = qs.pluginName + "|" + src;
									if (seenKeys.insert(dedupKey).second) {
										const std::size_t missing = totalCustom - coveredCustom.size();
										g_compatFindings.push_back({
											true,
											qs.pluginName,
											std::move(src),
											fmt::format("Race[] has HumanRace, missing {}/{} anthro races", missing, totalCustom)
										});
									}
								}
							} else if (var->is<RE::BSScript::Object>()) {
								auto elObj = RE::BSScript::get<RE::BSScript::Object>(*var);
								if (!elObj || !elObj->IsValid()) {
									continue;
								}
								const std::size_t elHandle = elObj->handle;
								if (elHandle == emptyHandle || !policy.HandleIsType(raceTypeID, elHandle)) {
									continue;
								}
								const auto* r = static_cast<const RE::TESRace*>(policy.GetObjectForHandle(raceTypeID, elHandle));
								if (r == humanRace) {
									std::string src = fmt::format("{}.{}", scriptName, propName.c_str());
									std::string dedupKey = qs.pluginName + "|" + src;
									if (seenKeys.insert(dedupKey).second) {
										g_compatFindings.push_back({
											false,
											qs.pluginName,
											std::move(src),
											"Hardcoded HumanRace property (may fail GetRace() == HumanRace checks)"
										});
									}
								}
							}
						}
					}
				}
			}

			std::sort(g_compatFindings.begin(), g_compatFindings.end(), [](const CompatFinding& a, const CompatFinding& b) {
				if (a.highSeverity != b.highSeverity) {
					return a.highSeverity > b.highSeverity;
				}
				if (a.plugin != b.plugin) {
					return a.plugin < b.plugin;
				}
				return a.source < b.source;
			});
		}

		template <class T>
		void BindExport(HMODULE a_mod, const char* a_name, T& a_out)
		{
			a_out = reinterpret_cast<T>(::GetProcAddress(a_mod, a_name));
		}

		void HelpTooltip(const char* a_tip)
		{
			if (g_api.IsItemHovered && g_api.SetTooltip && g_api.IsItemHovered(0)) {
				g_api.SetTooltip("%s", a_tip);
			}
		}

		void DrawText(std::string_view a_text)
		{
			if (g_api.TextUnformatted) {
				g_api.TextUnformatted(a_text.data(), a_text.data() + a_text.size());
			}
		}

		bool IsInLiveGameplay()
		{
			if (auto* ui = RE::UI::GetSingleton(); ui && ui->GetMenuOpen("MainMenu")) {
				return false;
			}
			auto* player = RE::PlayerCharacter::GetSingleton();
			return player && player->Get3D() != nullptr;
		}

		bool IsAllGoreDisabledByIni()
		{
			if (auto* ini = RE::INISettingCollection::GetSingleton()) {
				if (auto* s = ini->GetSetting("bDisableAllGore:General"sv)) {
					if (s->GetBinary()) {
						return true;
					}
				}
			}
			if (auto* pref = RE::INIPrefSettingCollection::GetSingleton()) {
				if (auto* s = pref->GetSetting("bDisableAllGore:General"sv)) {
					if (s->GetBinary()) {
						return true;
					}
				}
			}
			return false;
		}

		std::string EvaluatePlayerGibbableStatus(RE::PlayerCharacter* a_player)
		{
			if (!a_player || !a_player->race) {
				return "Unknown";
			}

			std::vector<std::string> blockers;
			if (IsAllGoreDisabledByIni()) {
				blockers.emplace_back("bDisableAllGore=1");
			}
			if (a_player->IsGodMode()) {
				blockers.emplace_back("God Mode");
			}
			if (a_player->IsImmortal()) {
				blockers.emplace_back("Immortal");
			}
			if (a_player->IsInvulnerable()) {
				blockers.emplace_back("Invulnerable");
			}
			if (a_player->boolFlags.all(RE::Actor::BOOL_FLAGS::kEssential) ||
				(a_player->GetNPC() && a_player->GetNPC()->IsEssential())) {
				blockers.emplace_back("Essential");
			}
			if (RE::PowerArmor::ActorInPowerArmor(*a_player)) {
				blockers.emplace_back("In Power Armor");
			}
			if ((a_player->race->data.flags & (1 << 4)) != 0) {
				blockers.emplace_back("Child race");
			}

			const auto* bptd = a_player->race->bodyPartData;
			if (!bptd) {
				blockers.emplace_back("No BodyPartData on race");
			} else if (!bptd->partArray[RE::BGSBodyPartData::PartType::Torso]) {
				blockers.emplace_back("BodyPartData missing Torso");
			}

			if (!blockers.empty()) {
				std::string joined;
				for (std::size_t i = 0; i < blockers.size(); ++i) {
					if (i > 0) {
						joined += ", ";
					}
					joined += blockers[i];
				}
				return fmt::format("No ({})", joined);
			}

			constexpr std::array<RE::BGSBodyPartData::PartType, 6> kCoreParts = {
				RE::BGSBodyPartData::PartType::Torso,
				RE::BGSBodyPartData::PartType::Head1,
				RE::BGSBodyPartData::PartType::LeftArm1,
				RE::BGSBodyPartData::PartType::RightArm1,
				RE::BGSBodyPartData::PartType::LeftLeg1,
				RE::BGSBodyPartData::PartType::RightLeg1
			};
			int coreCount = 0;
			for (auto pt : kCoreParts) {
				if (bptd->partArray[pt]) {
					++coreCount;
				}
			}

			const char* bptdEdid = bptd->GetFormEditorID();
			std::string bptdLabel;
			if (bptd->formID == 0x0000001Du) {
				bptdLabel = "DefaultBodyPartData";
			} else if (bptdEdid && bptdEdid[0]) {
				bptdLabel = bptdEdid;
			} else {
				bptdLabel = fmt::format("0x{:08X}", bptd->formID);
			}

			return fmt::format("Yes ({}, {}/6 core limbs)", bptdLabel, coreCount);
		}

		void __stdcall RenderSettingsPage()
		{
			if (!g_api.loaded) {
				return;
			}

			auto& reg = RaceRegistry::GetSingleton();
			auto& cfg = reg.GetMutableConfig();

			if (g_api.SeparatorText) {
				g_api.SeparatorText("AnthroCore Runtime Status");
			}

			DrawText(fmt::format("Discovered playable anthro races: {}", reg.GetRaceCount()));
			if (reg.GetLinkedHeadgearArmaCount() > 0) {
				DrawText(fmt::format(
					"Linked refitted headgear: {} ARMAs across {} ARMOs (zero ARMO overrides)",
					reg.GetLinkedHeadgearArmaCount(),
					reg.GetLinkedHeadgearArmoCount()));
			} else if (g_api.TextDisabled) {
				g_api.TextDisabled("Linked refitted headgear: none (optional headgear pack not installed)");
			}
			{
				std::string xmlTargets;
				if (reg.IsNafXmlWritten()) xmlTargets += "NAF";
				if (reg.IsAafXmlWritten()) {
					if (!xmlTargets.empty()) xmlTargets += " + ";
					xmlTargets += "AAF";
				}
				if (!xmlTargets.empty()) {
					DrawText(fmt::format(
						"NAF/AAF raceData XML: {} ({}) | Human keywords patched: {}",
						xmlTargets,
						reg.WasNafAafXmlUpdatedThisBoot() ? "updated this launch - reload NAF/restart once" : "up to date",
						reg.GetPatchedHumanKeywordCount()));
				} else {
					DrawText(fmt::format(
						"NAF/AAF raceData XML: not installed | Human keywords patched: {}",
						reg.GetPatchedHumanKeywordCount()));
				}
			}

			const bool inGame = IsInLiveGameplay();
			RE::PlayerCharacter* player = inGame ? RE::PlayerCharacter::GetSingleton() : nullptr;
			if (player && player->race) {
				const char* rName = player->race->GetFullName();
				const char* rEdid = player->race->formEditorID.c_str();
				const auto* dr = reg.FindRace(player->race);
				std::string tailStr = "none";
				if (dr && !dr->tailSlotIndices.empty()) {
					tailStr.clear();
					for (std::size_t i = 0; i < dr->tailSlotIndices.size(); ++i) {
						if (i > 0) tailStr += ", ";
						tailStr += std::to_string(30u + dr->tailSlotIndices[i]);
					}
				}
				DrawText(fmt::format(
					"Current player species: {} ({}) | Tail slot(s): {}",
					(rName && rName[0]) ? rName : (rEdid ? rEdid : "?"),
					rEdid ? rEdid : "?",
					tailStr));
				DrawText(fmt::format("Player gibbable: {}", EvaluatePlayerGibbableStatus(player)));
				HelpTooltip("Live check of bDisableAllGore, God/Immortal/Invulnerable/Essential state, Power Armor, race Child flag, and race BodyPartData.");
			} else if (g_api.TextDisabled) {
				g_api.TextDisabled("Load a save or start a New Game to use live player actions.");
			}

			if (g_api.Spacing) g_api.Spacing();
			if (g_api.SeparatorText) {
				g_api.SeparatorText("Player Actions");
			}

			if (inGame && player) {
				if (g_api.Button && g_api.Button("Open Species Picker", ImVec2{ 0.0f, 0.0f })) {
					if (g_api.CloseMenu) {
						g_api.CloseMenu();
					}
					RacePicker::GetSingleton().OpenStandalonePlayerPicker();
					g_statusBanner = "Queued species picker — closing menu...";
				}
				HelpTooltip("Closes this menu, opens the scrollable species picker, swaps your race cleanly, and reopens LooksMenu.");

				if (g_api.SameLine) g_api.SameLine(0.0f, 12.0f);

				if (g_api.Button && g_api.Button("Clear Saved Cosave Species Guard", ImVec2{ 0.0f, 0.0f })) {
					RacePicker::GetSingleton().ClearPersistedSpecies();
					g_statusBanner = "Cleared F4SE cosave species persistence for this save.";
				}
				HelpTooltip("Clears AnthroCore's saved species watchdog record for this save (useful if returning to vanilla Human).");

				bool tailHidden = RuntimeController::GetSingleton().IsManualTailHidden(player->GetFormID());
				if (g_api.Checkbox && g_api.Checkbox("Manually Hide Player Tail", &tailHidden)) {
					RuntimeController::GetSingleton().SetManualTailHidden(player->GetFormID(), tailHidden);
					g_statusBanner = tailHidden ? "Player tail hidden." : "Player tail visible.";
				}
				HelpTooltip("Temporarily hides your race's auto-detected skin tail (e.g. for bulky outfits or screenshots).");
			} else if (g_api.TextDisabled) {
				g_api.TextDisabled("In-game actions are available once loaded into the world.");
			}

			if (g_api.Spacing) g_api.Spacing();
			if (g_api.SeparatorText) {
				g_api.SeparatorText("Runtime Settings");
			}

			if (g_api.Checkbox) {
				g_api.Checkbox("Hide Skin Tail Inside Power Armor", &cfg.enableTailPowerArmorHide);
				HelpTooltip("Automatically hides your race's auto-detected skin tail while wearing Power Armor.");

				g_api.Checkbox("Hide Tail When Torso-Gibbed / Disintegrated", &cfg.enableTailGibHide);
				HelpTooltip("Hides lingering tail meshes on torso-gibbed, ash-piled, or gooified actors.");

				g_api.Checkbox("Enable MQ101 Post-Mirror Species Picker", &cfg.enableMirrorSpeciesPicker);
				HelpTooltip("Shows the New Game bathroom heads-up, Nate & Nora species pickers, and optional Spouse LooksMenu.");

				g_api.Checkbox("Log Unrefitted Headgear to AnthroCore.log", &cfg.enableUnrefittedHeadgearLog);
				HelpTooltip("Logs any worn headgear still falling back to HumanRace so offline refitters can target modded hats.");

				g_api.Checkbox("Write discovered_races.json at Startup", &cfg.dumpDiscoveredJson);
				HelpTooltip("Writes a lightweight active-race manifest to Data/F4SE/Plugins/AnthroCore/discovered_races.json.");

				g_api.Checkbox("Patch Missing ActorTypeHuman / ActorTypeNPC Keywords", &cfg.enableHumanKeywordPatch);
				HelpTooltip("Injects ActorTypeHuman and ActorTypeNPC onto discovered races in memory if missing (takes effect on next launch).");

				g_api.Checkbox("Auto-Generate NAF/AAF AnthroCore_raceData.xml", &cfg.generateNafAafRaceDataXml);
				HelpTooltip("Automatically registers all active anthro races on the Human skeleton in Data/NAF/ and/or Data/AAF/.");
			}

			if (g_api.Spacing) g_api.Spacing();
			if (g_api.Button && g_api.Button("Save Settings to AnthroCore.ini", ImVec2{ 0.0f, 0.0f })) {
				if (reg.SaveConfig()) {
					g_statusBanner = "Saved to Data/F4SE/Plugins/AnthroCore/AnthroCore.ini";
				} else {
					g_statusBanner = "Failed to write AnthroCore.ini (check AnthroCore.log).";
				}
			}
			HelpTooltip("Persists the toggles above to Data/F4SE/Plugins/AnthroCore/AnthroCore.ini.");

			if (!g_statusBanner.empty()) {
				if (g_api.Spacing) g_api.Spacing();
				if (g_api.Separator) g_api.Separator();
				DrawText(g_statusBanner);
			}
		}

		void __stdcall RenderDiscoveredRacesPage()
		{
			if (!g_api.loaded) {
				return;
			}

			const auto& reg = RaceRegistry::GetSingleton();
			const auto& races = reg.GetAllRaces();

			if (g_api.SeparatorText) {
				g_api.SeparatorText("Zero-Config Discovered Races");
			}
			DrawText(fmt::format("Active playable adult custom races detected at startup: {}", races.size()));
			if (g_api.Spacing) g_api.Spacing();

			if (races.empty()) {
				if (g_api.TextDisabled) {
					g_api.TextDisabled("No custom playable anthro races found in the current load order.");
				}
				return;
			}

			if (g_api.BeginTable && g_api.EndTable && g_api.TableSetupColumn &&
				g_api.TableHeadersRow && g_api.TableNextRow && g_api.TableNextColumn) {
				const int flags = kImGuiTableFlags_Resizable | kImGuiTableFlags_RowBg |
								  kImGuiTableFlags_Borders | kImGuiTableFlags_ScrollY;
				if (g_api.BeginTable("AnthroCoreRacesTable", 5, flags, ImVec2{ 0.0f, 0.0f }, 0.0f)) {
					g_api.TableSetupColumn("Display Name", kImGuiTableColumnFlags_WidthStretch, 0.24f, 0u);
					g_api.TableSetupColumn("EditorID", kImGuiTableColumnFlags_WidthStretch, 0.26f, 0u);
					g_api.TableSetupColumn("Plugin", kImGuiTableColumnFlags_WidthStretch, 0.26f, 0u);
					g_api.TableSetupColumn("Heads", kImGuiTableColumnFlags_WidthFixed, 58.0f, 0u);
					g_api.TableSetupColumn("Tail Slot(s)", kImGuiTableColumnFlags_WidthFixed, 86.0f, 0u);
					g_api.TableHeadersRow();

					for (const auto& r : races) {
						g_api.TableNextRow(0, 0.0f);

						g_api.TableNextColumn();
						const char* nm = (r->race && r->race->GetFullName() && r->race->GetFullName()[0])
							? r->race->GetFullName()
							: r->edid.c_str();
						DrawText(nm);

						g_api.TableNextColumn();
						DrawText(r->edid);

						g_api.TableNextColumn();
						DrawText(r->pluginName);

						g_api.TableNextColumn();
						std::string heads;
						if (!r->headNifMale.empty()) heads += "M";
						if (!r->headNifFemale.empty()) heads += "F";
						DrawText(heads.empty() ? "-" : heads);

						g_api.TableNextColumn();
						if (r->tailSlotIndices.empty()) {
							DrawText("-");
						} else {
							std::string slots;
							for (std::size_t i = 0; i < r->tailSlotIndices.size(); ++i) {
								if (i > 0) slots += ", ";
								slots += std::to_string(30u + r->tailSlotIndices[i]);
							}
							DrawText(slots);
						}
					}

					g_api.EndTable();
				}
			}
		}

		void __stdcall RenderCompatibilityAuditPage()
		{
			if (!g_api.loaded) {
				return;
			}

			const bool inGame = IsInLiveGameplay();
			if (!g_compatScanned || (inGame && !g_compatScannedScripts)) {
				RunCompatibilityAudit(inGame);
			}

			const auto& reg = RaceRegistry::GetSingleton();
			if (g_api.SeparatorText) {
				g_api.SeparatorText("NAF / AAF & Submod Compatibility Audit");
			}

			std::size_t highCount = 0;
			std::size_t warnCount = 0;
			for (const auto& f : g_compatFindings) {
				if (f.highSeverity) ++highCount;
				else ++warnCount;
			}

			DrawText(fmt::format(
				"Scan scope: FormLists{} | Confirmed gaps: {} | Hardcoded HumanRace warnings: {}",
				g_compatScannedScripts ? " + live Quest Papyrus scripts" : " (load a save to also scan live Quest scripts)",
				highCount,
				warnCount));

			if (reg.WasNafAafXmlUpdatedThisBoot()) {
				DrawText("Note: AnthroCore_raceData.xml was updated on this launch — restart once (or reload NAF) if newly added races aren't recognized yet.");
			}

			if (g_api.Spacing) g_api.Spacing();
			if (g_api.Button && g_api.Button("Rescan Compatibility", ImVec2{ 0.0f, 0.0f })) {
				RunCompatibilityAudit(inGame);
				g_compatBanner = fmt::format("Rescanned: {} finding(s).", g_compatFindings.size());
			}
			HelpTooltip("Re-scans all non-vanilla FormLists and live bound Quest Papyrus scripts for missing anthro races.");

			if (g_api.SameLine) g_api.SameLine(0.0f, 12.0f);

			if (g_api.Button && g_api.Button("Dump Report to AnthroCore.log", ImVec2{ 0.0f, 0.0f })) {
				F4SE::log::info("=== AnthroCore Compatibility Audit ({} findings: {} high, {} warn) ===",
					g_compatFindings.size(), highCount, warnCount);
				for (const auto& f : g_compatFindings) {
					F4SE::log::info("  [{}] {} | {} | {}",
						f.highSeverity ? "MISSING" : "WARN",
						f.plugin,
						f.source,
						f.detail);
				}
				g_compatBanner = fmt::format("Dumped {} finding(s) to AnthroCore.log.", g_compatFindings.size());
			}
			HelpTooltip("Writes the full compatibility table below to My Games/Fallout4/F4SE/AnthroCore.log.");

			if (!g_compatBanner.empty()) {
				if (g_api.SameLine) g_api.SameLine(0.0f, 12.0f);
				DrawText(g_compatBanner);
			}

			if (g_api.Spacing) g_api.Spacing();

			if (g_compatFindings.empty()) {
				if (g_api.TextDisabled) {
					g_api.TextDisabled("No incompatible FormLists or Quest script Race[] arrays detected.");
				}
				return;
			}

			if (g_api.BeginTable && g_api.EndTable && g_api.TableSetupColumn &&
				g_api.TableHeadersRow && g_api.TableNextRow && g_api.TableNextColumn) {
				const int flags = kImGuiTableFlags_Resizable | kImGuiTableFlags_RowBg |
								  kImGuiTableFlags_Borders | kImGuiTableFlags_ScrollY;
				if (g_api.BeginTable("AnthroCoreCompatTable", 4, flags, ImVec2{ 0.0f, 0.0f }, 0.0f)) {
					g_api.TableSetupColumn("Level", kImGuiTableColumnFlags_WidthFixed, 68.0f, 0u);
					g_api.TableSetupColumn("Plugin", kImGuiTableColumnFlags_WidthStretch, 0.24f, 0u);
					g_api.TableSetupColumn("FormList / Script.Property", kImGuiTableColumnFlags_WidthStretch, 0.32f, 0u);
					g_api.TableSetupColumn("Details", kImGuiTableColumnFlags_WidthStretch, 0.44f, 0u);
					g_api.TableHeadersRow();

					for (const auto& f : g_compatFindings) {
						g_api.TableNextRow(0, 0.0f);

						g_api.TableNextColumn();
						DrawText(f.highSeverity ? "MISSING" : "WARN");

						g_api.TableNextColumn();
						DrawText(f.plugin);

						g_api.TableNextColumn();
						DrawText(f.source);

						g_api.TableNextColumn();
						DrawText(f.detail);
					}

					g_api.EndTable();
				}
			}
		}
	}

	void MenuFrameworkUI::TryRegister()
	{
		if (g_api.loaded) {
			return;
		}
		HMODULE mod = ::GetModuleHandleW(L"F4SEMenuFramework.dll");
		if (!mod) {
			F4SE::log::info("F4SE Menu Framework not detected; skipping optional in-game menu panel");
			return;
		}

		BindExport(mod, "AddSectionItem", g_api.AddSectionItem);
		BindExport(mod, "CloseMenu", g_api.CloseMenu);
		BindExport(mod, "igTextUnformatted", g_api.TextUnformatted);
		BindExport(mod, "igTextDisabled", g_api.TextDisabled);
		BindExport(mod, "igTextWrapped", g_api.TextWrapped);
		BindExport(mod, "igSeparator", g_api.Separator);
		BindExport(mod, "igSeparatorText", g_api.SeparatorText);
		BindExport(mod, "igSpacing", g_api.Spacing);
		BindExport(mod, "igSameLine", g_api.SameLine);
		BindExport(mod, "igCheckbox", g_api.Checkbox);
		BindExport(mod, "igButton", g_api.Button);
		BindExport(mod, "igBeginTable", g_api.BeginTable);
		BindExport(mod, "igEndTable", g_api.EndTable);
		BindExport(mod, "igTableSetupColumn", g_api.TableSetupColumn);
		BindExport(mod, "igTableHeadersRow", g_api.TableHeadersRow);
		BindExport(mod, "igTableNextRow", g_api.TableNextRow);
		BindExport(mod, "igTableNextColumn", g_api.TableNextColumn);
		BindExport(mod, "igIsItemHovered", g_api.IsItemHovered);
		BindExport(mod, "igSetTooltip", g_api.SetTooltip);

		if (!g_api.AddSectionItem || !g_api.TextUnformatted) {
			F4SE::log::warn("F4SEMenuFramework.dll loaded, but required exports were missing; skipping menu panel");
			return;
		}

		g_api.loaded = true;
		g_api.AddSectionItem("AnthroCore/Settings & Tools", RenderSettingsPage);
		g_api.AddSectionItem("AnthroCore/Discovered Races", RenderDiscoveredRacesPage);
		g_api.AddSectionItem("AnthroCore/Compatibility Audit", RenderCompatibilityAuditPage);
		F4SE::log::info("Registered optional F4SE Menu Framework pages (Settings & Tools, Discovered Races, Compatibility Audit)");
	}
}
