#include "RacePicker.h"

namespace AnthroCore
{
	namespace
	{
		constexpr std::uint32_t kPlayerNpcFormID = 0x00000007u;
		constexpr std::uint32_t kMQ101QuestFormID = 0x0001ED86u;
		constexpr std::uint32_t kTutorialQuestFormID = 0x00160147u;
		constexpr std::uint16_t kTutorialMirrorDoneStage = 2025u;
		constexpr std::uint32_t kPowerArmorRaceFormID = 0x0001D31Eu;
		constexpr std::uint32_t kChangeNpcRace = 0x02000000u;
		constexpr std::uint32_t kChangeNpcFace = 0x00000800u;
		constexpr std::uint32_t kSpouseMaleNpcFormID = 0x000A7D34u;
		constexpr std::uint32_t kSpouseFemaleNpcFormID = 0x000A7D35u;
		constexpr std::uint16_t kMQ101PostMirrorStageCutoff = 35u;
		constexpr std::size_t kMaxScrollableOptionsPerPage = 200u;
		constexpr float kPi = 3.14159265f;
		constexpr float kTwoPi = 6.28318530f;

		// Native Fallout 4 Actor::SwitchRace(TESRace* a_race, bool a_playerRace, bool a_castPermanentMagic)
		// (1.10.163.0 RVA 0x0DB6BA0 -> Address Library REL::ID(982494)).
		// Identical to what Cmd_SetRace_Execute and Papyrus Actor.SetRace call internally,
		// but synchronous (avoiding async Console::ExecuteCommand ordering races) and passes
		// the TESRace* directly without relying on the EditorID hash table.
		void SwitchActorRaceNative(RE::Actor* a_actor, RE::TESRace* a_targetRace, bool a_isPlayer)
		{
			using func_t = void (*)(RE::Actor*, RE::TESRace*, bool, bool);
			REL::Relocation<func_t> func{ REL::ID(982494) };
			func(a_actor, a_targetRace, a_isPlayer, true);
		}

		// Native Fallout 4 TESNPC::SetAlternateHeadPartList(const TESNPC*, BGSHeadPart**, uint32_t)
		// (1.10.163.0 RVA 0x05C0390 -> Address Library REL::ID(597046)).
		// Used instead of CommonLibF4's TESNPC::GetAlternateHeadPartListMap() / UsingAlternateHeadPartList(),
		// whose upstream CommonLibF4 header declares the map value as BSTArray by value instead of BSTArray*.
		void SetAlternateHeadPartListNative(const RE::TESNPC* a_npc, RE::BGSHeadPart** a_parts, std::uint32_t a_count)
		{
			if (!a_npc) {
				return;
			}
			using func_t = void (*)(const RE::TESNPC*, RE::BGSHeadPart**, std::uint32_t);
			REL::Relocation<func_t> func{ REL::ID(597046) };
			func(a_npc, a_parts, a_count);
		}

		float Wrap2Pi(float a_rad) noexcept
		{
			float r = std::fmod(a_rad, kTwoPi);
			if (r < 0.0f) {
				r += kTwoPi;
			}
			return r;
		}

		float ShortestAngleDiff(float a_a, float a_b) noexcept
		{
			float d = Wrap2Pi(a_a - a_b);
			if (d > kPi) {
				d -= kTwoPi;
			}
			return d;
		}

		RE::Setting* FindIniSetting(std::string_view a_name)
		{
			if (auto* ini = RE::INISettingCollection::GetSingleton()) {
				if (auto* s = ini->GetSetting(a_name)) {
					return s;
				}
			}
			if (auto* pref = RE::INIPrefSettingCollection::GetSingleton()) {
				if (auto* s = pref->GetSetting(a_name)) {
					return s;
				}
			}
			return nullptr;
		}

		// Self-calibrating front-facing camera setter for FO4 ThirdPersonState.
		// In FO4 ThirdPersonState::UpdateRotation():
		//   fTargetYaw = UseScreenSpaceMovement() ? 0.0f : player->GetHeading();
		//   if (GetFreeRotationMode() && applyOffsets) fTargetYaw += freeRotation.x;
		// And in ThirdPersonState::UpdateTranslation() with bApplyCameraNodeAnimations=false:
		//   dist = (fVanityModeMaxDist - fVanityModeMinDist) * fCurrentZoomOffset + fVanityModeMinDist
		// Vanilla fVanityModeMinDist is 0.0, so zoom MUST be >0 (~65u portrait distance) or the
		// camera sits at 0.0u inside the player's head!
		void SnapThirdPersonCameraToFacePlayer(
			RE::PlayerCamera* a_cam,
			RE::ThirdPersonState* a_tp,
			float a_playerYaw)
		{
			if (!a_cam || !a_tp) {
				return;
			}
			const float desiredFrontYaw = Wrap2Pi(a_playerYaw + kPi);

			constexpr float kDesiredPortraitDist = 65.0f;
			float minDist = 0.0f;
			float maxDist = 150.0f;
			if (auto* s = FindIniSetting("fVanityModeMinDist:Camera"sv)) {
				minDist = s->GetFloat();
			}
			if (auto* s = FindIniSetting("fVanityModeMaxDist:Camera"sv)) {
				maxDist = s->GetFloat();
			}
			float portraitZoom = (maxDist > minDist + 1.0f)
				? ((kDesiredPortraitDist - minDist) / (maxDist - minDist))
				: 0.43f;
			portraitZoom = std::clamp(portraitZoom, 0.12f, 0.85f);

			a_tp->zoomingInto1st = false;
			a_tp->show3rdPersonModel = true;
			a_tp->applyOffsets = true;
			a_tp->freeRotationEnabled = true;
			a_tp->animatorMode = true;
			a_tp->targetZoomOffset = portraitZoom;
			a_tp->currentZoomOffset = portraitZoom;
			a_tp->cameraHeightAdjust = 0.0f;
			a_tp->targetShoulderOffset.x = 0.0f;
			a_tp->currentShoulderOffset.x = 0.0f;

			// Attempt 1: world-yaw convention (UseScreenSpaceMovement() == true in FO4)
			a_tp->freeRotation = RE::NiPoint2{ desiredFrontYaw, 0.0f };
			a_tp->UpdateRotation();

			// Verify result; if UpdateRotation() added playerYaw on top (UseScreenSpaceMovement() == false),
			// switch to relative offset (pi) so currentYaw lands squarely on desiredFrontYaw.
			if (std::fabs(ShortestAngleDiff(a_tp->currentYaw, desiredFrontYaw)) > 0.25f) {
				a_tp->freeRotation = RE::NiPoint2{ kPi, 0.0f };
				a_tp->UpdateRotation();
			}
			a_tp->targetShoulderOffset.x = 0.0f;
			a_tp->currentShoulderOffset.x = 0.0f;
			a_tp->rootOffset.x = 0.0f;
			a_tp->sideOffsetCollisionBlend.x = 0.0f;
		}

		constexpr std::uint32_t kCosaveRecordRace = 'RACE';
		constexpr std::uint32_t kCosaveVersionRace = 1u;

		struct CosaveRaceRecordV1
		{
			std::uint32_t playerRaceFormID{ 0 };
			std::uint32_t spouseRaceFormID{ 0 };
		};
		static_assert(sizeof(CosaveRaceRecordV1) == 8u);

		struct RawBSStringLayout
		{
			char* data;
			std::uint16_t size;
			std::uint16_t capacity;
			std::uint32_t pad;
		};
		static_assert(sizeof(RawBSStringLayout) == sizeof(RE::BSStringT<char>));

		// Allocates a Fallout 4 MemoryManager-backed BSStringT<char> matching the engine's
		// DynamicMemoryManagementPol (RE::calloc / RE::free) so MessageBoxData owns & frees it cleanly.
		RE::BSStringT<char> MakeEngineBSString(std::string_view a_text)
		{
			RE::BSStringT<char> out;
			const std::size_t len = std::min<std::size_t>(a_text.size(), 512u);
			const auto cap = static_cast<std::uint16_t>(len + 1u);
			if (char* buf = RE::calloc<char>(cap)) {
				if (len > 0) {
					std::memcpy(buf, a_text.data(), len);
				}
				buf[len] = '\0';
				auto* raw = reinterpret_cast<RawBSStringLayout*>(&out);
				raw->data = buf;
				raw->size = static_cast<std::uint16_t>(len);
				raw->capacity = cap;
			}
			return out;
		}

		// Finds our freshly queued MessageBoxData (matched strictly by callback pointer so we
		// never touch any other mod's message box) and appends buttons 4..N so Fallout 4's
		// vanilla MessageBoxMenu.swf BSScrollingList scrolls smoothly through all species.
		bool TryExpandQueuedMessageBox(
			RE::MessageMenuManager* a_mgr,
			const RE::IMessageBoxCallback* a_cb,
			const std::vector<std::string>& a_allLabels)
		{
			if (!a_mgr || !a_cb || a_allLabels.size() <= 4u) {
				return false;
			}

			auto expandMsg = [&](RE::MessageBoxData* a_msg, const char* a_source) -> bool {
				if (!a_msg || a_msg->callback.get() != a_cb) {
					return false;
				}
				if (a_msg->buttonText.size() != 4u) {
					return false;
				}
				// Verify runtime BSStringT<char> layout matches buttonText[0] created by the engine
				const auto& sample = a_msg->buttonText[0];
				const char* samplePtr = sample.c_str();
				if (!samplePtr || sample.size() != std::strlen(samplePtr)) {
					F4SE::log::warn("Skipping native MessageBoxData expansion: unexpected BSStringT layout");
					return false;
				}

				const std::size_t sampleSize = sample.size();
				const std::size_t sampleCap = sample.capacity();
				for (std::uint32_t i = 0u; i < 4u; ++i) {
					a_msg->buttonText[i] = MakeEngineBSString(a_allLabels[i]);
				}
				for (std::size_t i = 4u; i < a_allLabels.size(); ++i) {
					a_msg->buttonText.push_back(MakeEngineBSString(a_allLabels[i]));
				}
				F4SE::log::info(
					"Expanded native MessageBoxMenu to {} scrollable option(s) (source={}, sampleCap={}/{})",
					a_msg->buttonText.size(), a_source, sampleSize, sampleCap);
				return true;
			};

			{
				RE::BSAutoWriteLock lk(a_mgr->messageRWLock);
				for (std::uint32_t i = a_mgr->messages.size(); i-- > 0u;) {
					if (expandMsg(a_mgr->messages[i], "MessageMenuManager")) {
						return true;
					}
				}
			}

			if (auto* uiq = RE::UIMessageQueue::GetSingleton()) {
				const std::uintptr_t expectedVtbl =
					REL::Relocation<std::uintptr_t>{ RE::MessageBoxData::VTABLE[0] }.address();
				RE::BSAutoLock lk(uiq->uiMessagesLock);
				for (std::uint32_t i = uiq->messages.size(); i-- > 0u;) {
					auto* um = uiq->messages[i].get();
					if (!um || um->type != RE::UI_MESSAGE_TYPE::kShow || um->menu != "MessageBoxMenu"sv) {
						continue;
					}
					if (auto* data = um->QData()) {
						// Verify exact MessageBoxData vtable before casting (avoid reading past smaller IUIMessageData subclasses)
						const auto actualVtbl = *reinterpret_cast<const std::uintptr_t*>(data);
						if (actualVtbl == expectedVtbl &&
							expandMsg(static_cast<RE::MessageBoxData*>(data), "UIMessageQueue")) {
							return true;
						}
					}
				}
			}

			F4SE::log::info("Native MessageBoxData not found in queue after Create(); keeping 4-button pagination fallback");
			return false;
		}

		class LambdaMessageCallback final : public RE::IMessageBoxCallback
		{
		public:
			explicit LambdaMessageCallback(std::function<void(std::uint8_t)> a_fn) :
				_fn(std::move(a_fn))
			{}

			void operator()(std::uint8_t a_buttonIdx) override
			{
				if (_fn) {
					_fn(a_buttonIdx);
				}
			}

		private:
			std::function<void(std::uint8_t)> _fn;
		};

		// Safely replaces existing headpart slots in-place (zero Bethesda-heap reallocation),
		// strips incompatible leftover headparts / extraParts (e.g. Human Nora hairlines/headrear),
		// and resets stale FaceGen tint/morph containers before Reset3D.
		void AlignNpcHeadPartsToRace(RE::TESNPC* a_npc, RE::TESRace* a_race)
		{
			if (!a_npc || !a_race) {
				return;
			}
			const int sex = (a_npc->GetSex() == 1) ? 1 : 0;
			const auto* frd = a_race->faceRelatedData[sex];
			if (!frd || !frd->headParts || frd->headParts->empty()) {
				frd = a_race->faceRelatedData[1 - sex];
			}
			if (!frd || !frd->headParts) {
				return;
			}

			// Map first valid non-extra default BGSHeadPart per HeadPartType from the target race
			std::unordered_map<std::int32_t, RE::BGSHeadPart*> defaultsByType;
			std::vector<std::int32_t> defaultOrder;
			for (auto* hp : *frd->headParts) {
				if (!hp || hp->IsExtraPart()) continue;
				const auto t = static_cast<std::int32_t>(hp->type.underlying());
				if (!defaultsByType.contains(t)) {
					defaultsByType.emplace(t, hp);
					defaultOrder.push_back(t);
				}
			}

			// Compact NPC's existing headparts buffer in-place so ONLY target-race defaults remain
			// (strips leftover Human Nora hair, hairline extraParts, headrear, eyebrows, etc.).
			if (a_npc->headParts && a_npc->numHeadParts > 0) {
				const std::int8_t origCount = a_npc->numHeadParts;
				std::string beforeList;
				for (std::int8_t i = 0; i < origCount; ++i) {
					if (auto* hp = a_npc->headParts[i]) {
						if (!beforeList.empty()) beforeList += ", ";
						beforeList += fmt::format("{}(t={},ex={})",
							hp->formEditorID.c_str() ? hp->formEditorID.c_str() : "?",
							static_cast<int>(hp->type.underlying()),
							hp->IsExtraPart() ? 1 : 0);
					}
				}

				std::unordered_set<std::int32_t> placedTypes;
				std::int8_t writeIdx = 0;
				for (std::int8_t i = 0; i < origCount; ++i) {
					auto* cur = a_npc->headParts[i];
					if (!cur || cur->IsExtraPart()) continue;
					const auto t = static_cast<std::int32_t>(cur->type.underlying());
					if (const auto it = defaultsByType.find(t); it != defaultsByType.end()) {
						if (placedTypes.insert(t).second) {
							a_npc->headParts[writeIdx++] = it->second;
						}
					}
				}
				// Fill any target-race default headpart types not yet present if buffer has room
				for (std::int32_t t : defaultOrder) {
					if (writeIdx >= origCount) break;
					if (placedTypes.insert(t).second) {
						a_npc->headParts[writeIdx++] = defaultsByType[t];
					}
				}
				for (std::int8_t i = writeIdx; i < origCount; ++i) {
					a_npc->headParts[i] = nullptr;
				}
				a_npc->numHeadParts = writeIdx;

				std::string afterList;
				for (std::int8_t i = 0; i < writeIdx; ++i) {
					if (auto* hp = a_npc->headParts[i]) {
						if (!afterList.empty()) afterList += ", ";
						afterList += fmt::format("{}(t={})",
							hp->formEditorID.c_str() ? hp->formEditorID.c_str() : "?",
							static_cast<int>(hp->type.underlying()));
					}
				}
				F4SE::log::info(
					"Aligned headParts for 0x{:08X} -> {}: [{}] => [{}]",
					a_npc->GetFormID(),
					a_race->formEditorID.c_str() ? a_race->formEditorID.c_str() : "?",
					beforeList, afterList);
			}

			// Clear any engine AlternateHeadPartList entry created by TESNPC::SwitchRace or
			// CharGen so Fallout 4 renders strictly from our clean aligned TESNPC::headParts[]
			// (also avoids touching CommonLibF4's mismatched GetAlternateHeadPartListMap()).
			SetAlternateHeadPartListNative(a_npc, nullptr, 0);

			// Update default face details texture set
			if (a_npc->headRelatedData && frd->defaultFaceDetailsTextureSet) {
				a_npc->headRelatedData->faceDetails = frd->defaultFaceDetailsTextureSet;
			}

			// Clear stale human morph/sculpt values safely without freeing container pointers
			if (a_npc->morphSliderValues) {
				a_npc->morphSliderValues->clear();
			}
			if (a_npc->facialBoneRegionSliderValues) {
				a_npc->facialBoneRegionSliderValues->clear();
			}
			if (a_npc->morphRegionSliderValues) {
				a_npc->morphRegionSliderValues->clear();
			}
		}

		// Audits every headpart currently attached to an actor (both TESNPC::headParts and
		// AlternateHeadPartListMap) right after race select and again right before LooksMenu opens.
		// If any foreign/human/extra part snuck back in, re-aligns cleanly and resets 3D.
		void VerifyNpcHeadPartsForRace(RE::Actor* a_actor, RE::TESRace* a_race, const char* a_phase)
		{
			if (!a_actor || !a_race) {
				return;
			}
			auto* npc = a_actor->GetNPC();
			if (!npc) {
				return;
			}
			const int sex = (npc->GetSex() == 1) ? 1 : 0;
			const auto* frd = a_race->faceRelatedData[sex];
			if (!frd || !frd->headParts || frd->headParts->empty()) {
				frd = a_race->faceRelatedData[1 - sex];
			}
			if (!frd || !frd->headParts) {
				return;
			}

			std::unordered_set<const RE::BGSHeadPart*> allowedParts;
			for (const auto* hp : *frd->headParts) {
				if (!hp) continue;
				allowedParts.insert(hp);
				for (const auto* ex : hp->extraParts) {
					if (ex) allowedParts.insert(ex);
				}
			}

			auto isExpected = [&](const RE::BGSHeadPart* a_hp) -> bool {
				if (!a_hp) return true;
				if (allowedParts.contains(a_hp)) return true;
				if (a_hp->type == RE::BGSHeadPart::HeadPartType::kMeatcaps) return true;
				if (!a_hp->IsExtraPart() && a_hp->validRaces && a_hp->validRaces->ContainsItem(a_race)) {
					return true;
				}
				return false;
			};

			std::string unexpected;
			std::size_t totalChecked = 0;
			auto scanList = [&](std::span<RE::BGSHeadPart*> a_parts, const char* a_src) {
				for (auto* hp : a_parts) {
					if (!hp) continue;
					++totalChecked;
					if (!isExpected(hp)) {
						if (!unexpected.empty()) unexpected += ", ";
						unexpected += fmt::format("{}:{} (t={},ex={})",
							a_src,
							hp->formEditorID.c_str() ? hp->formEditorID.c_str() : "?",
							static_cast<int>(hp->type.underlying()),
							hp->IsExtraPart() ? 1 : 0);
					}
				}
			};

			if (npc->headParts && npc->numHeadParts > 0) {
				scanList({ npc->headParts, static_cast<std::size_t>(npc->numHeadParts) }, "base");
			}
			// Always ensure no alternate headpart overlay remains active on this NPC
			SetAlternateHeadPartListNative(npc, nullptr, 0);

			const char* raceEdid = a_race->formEditorID.c_str() ? a_race->formEditorID.c_str() : "?";
			if (!unexpected.empty()) {
				F4SE::log::warn(
					"HeadPart audit [{}] caught unexpected part(s) on 0x{:08X} ({}): [{}]; re-aligning & resetting 3D",
					a_phase, npc->GetFormID(), raceEdid, unexpected);
				AlignNpcHeadPartsToRace(npc, a_race);
				a_actor->Reset3D(true, 0, true, 0);
			} else {
				F4SE::log::info(
					"HeadPart audit [{}] clean on 0x{:08X} ({}): {} part(s), 0 unexpected",
					a_phase, npc->GetFormID(), raceEdid, totalChecked);
			}
		}
	}

	void RacePicker::InstallSink()
	{
		if (_sinkInstalled) {
			return;
		}
		if (auto* ui = RE::UI::GetSingleton()) {
			ui->RegisterSink<RE::MenuOpenCloseEvent>(this);
			_sinkInstalled = true;
			F4SE::log::info("Installed AnthroCore MenuOpenCloseEvent sink for MQ101 species picker");
		}
	}

	void RacePicker::CheckForConflictingPlayerEsps()
	{
		// Always snapshot original ESM/ESP-loaded base NPC state once at kGameDataReady (even if
		// mirror picker is disabled) so ResetSessionState() can cleanly restore formRace, headParts,
		// and faceDetails on New Game / Load Save (preventing cross-session brownface / missing brows).
		auto captureSnapshot = [](std::uint32_t a_formID, BaseNpcSnapshot& a_out) {
			const auto* npc = RE::TESForm::GetFormByID<RE::TESNPC>(a_formID);
			if (!npc) return;
			a_out.formRace = npc->formRace;
			a_out.originalRace = npc->originalRace;
			a_out.faceDetails = npc->headRelatedData ? npc->headRelatedData->faceDetails : nullptr;
			a_out.origHeadPartsPtr = npc->headParts;
			a_out.headParts.clear();
			if (npc->headParts && npc->numHeadParts > 0) {
				a_out.headParts.reserve(static_cast<std::size_t>(npc->numHeadParts));
				for (std::int8_t i = 0; i < npc->numHeadParts; ++i) {
					a_out.headParts.push_back(npc->headParts[i]);
				}
			}
		};
		captureSnapshot(kPlayerNpcFormID, _origPlayerSnapshot);
		captureSnapshot(kSpouseMaleNpcFormID, _origSpouseMaleSnapshot);
		captureSnapshot(kSpouseFemaleNpcFormID, _origSpouseFemaleSnapshot);

		const auto& reg = RaceRegistry::GetSingleton();
		if (!reg.GetConfig().enableMirrorSpeciesPicker) {
			return;
		}
		auto* humanRace = reg.GetHumanRace();
		if (!humanRace) {
			return;
		}

		struct TargetCheck
		{
			std::uint32_t formID;
			const char* label;
		};
		constexpr std::array<TargetCheck, 3> kChecks = { {
			{ kPlayerNpcFormID, "Player" },
			{ kSpouseMaleNpcFormID, "Nate (MQ101 Spouse)" },
			{ kSpouseFemaleNpcFormID, "Nora (MQ101 Spouse)" },
		} };

		std::vector<std::string> findings;
		std::unordered_set<std::string> seen;

		for (const auto& chk : kChecks) {
			const auto* npc = RE::TESForm::GetFormByID<RE::TESNPC>(chk.formID);
			if (!npc) continue;
			const auto* npcRace = npc->formRace;
			if (!npcRace || npcRace == humanRace) continue;

			const auto* winFile = npc->GetFile(-1);
			const std::string pluginName = (winFile && winFile->filename[0]) ? winFile->filename : "Unknown.esp";
			const char* raceName = npcRace->GetFullName();
			const std::string raceDisp = (raceName && raceName[0])
				? std::string(raceName)
				: (npcRace->formEditorID.c_str() ? npcRace->formEditorID.c_str() : "CustomRace");

			const std::string key = pluginName + "|" + raceDisp;
			if (seen.insert(key).second) {
				findings.push_back(fmt::format("- {} ({} -> {})", pluginName, chk.label, raceDisp));
			}
			F4SE::log::warn(
				"Conflicting Player/Spouse override detected: {} overrides {} (0x{:08X}) to {}",
				pluginName, chk.label, chk.formID, raceDisp);
		}

		if (findings.empty()) {
			return;
		}

		{
			std::scoped_lock lk(_mutex);
			_conflictingPlayerEspLines = std::move(findings);
		}

		// If MainMenu is already open at kGameDataReady, show warning immediately;
		// otherwise MenuOpenCloseEvent will show it the instant MainMenu opens.
		if (auto* ui = RE::UI::GetSingleton(); ui && ui->GetMenuOpen("MainMenu")) {
			ShowConflictWarningIfNeeded();
		}
	}

	void RacePicker::ShowConflictWarningIfNeeded()
	{
		std::vector<std::string> lines;
		{
			std::scoped_lock lk(_mutex);
			if (_conflictWarningShown || _conflictingPlayerEspLines.empty()) {
				return;
			}
			_conflictWarningShown = true;
			lines = _conflictingPlayerEspLines;
		}

		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!mgr) {
			return;
		}

		std::string body =
			"AnthroCore detected active plugin(s) overriding the Player or MQ101 Spouse race:\n\n";
		for (const auto& ln : lines) {
			body += ln + "\n";
		}
		body +=
			"\nAnthroCore's built-in species picker replaces Player-override ESPs.\n"
			"Please disable Player-override ESPs (keep your main race ESPs enabled) to avoid MQ101 mirror issues.";

		auto* cb = new LambdaMessageCallback([this](std::uint8_t a_btn) {
			if (a_btn == 1) {
				std::scoped_lock lk(_mutex);
				_pickerDisabledForLaunch = true;
				F4SE::log::info("User chose to disable AnthroCore mirror picker for this session due to Player-override ESP");
			}
		});

		mgr->Create(
			"AnthroCore - Player Race ESP Conflict",
			body.c_str(),
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			"Continue Anyway",
			"Disable Picker (This Session)",
			nullptr,
			nullptr,
			true);
	}

	void RacePicker::ResetSessionState()
	{
		bool releaseLock = false;
		{
			std::scoped_lock lk(_mutex);
			releaseLock = _transitionInputLocked;
			_transitionInputLocked = false;
			_stage = Stage::kIdle;
			_headsUpShownThisSession = false;
			_userSkippedMQ101 = false;
			_standaloneMode = false;
			_reopenLooksMenuAfterSwap = false;
			_reopenedLooksMenuOpened = false;
			_needsPostOpenCameraSnap = false;
			_hasMirrorCloseAnchor = false;
			_delayTimer = 0.0f;
			_mirrorExitElapsed = 0.0f;
			_mirrorPostClearTimer = 0.0f;
			_watchdogPollTimer = 0.0f;
			_watchdogCooldown = 0.0f;
			_watchdogRetries = 0;
			_mirrorClosePos = {};
			_mirrorCloseYaw = 0.0f;
			_selectedPlayerRace = nullptr;
			_selectedSpouseRace = nullptr;
			_persistedPlayerRaceFormID = 0;
			_persistedSpouseRaceFormID = 0;
			_pendingMainThreadAction = nullptr;
		}
		if (releaseLock) {
			if (auto* pc = RE::PlayerControls::GetSingleton()) {
				pc->blockPlayerInput = false;
			}
		}
		RestoreShoulderOffsetAfterLooksMenu();

		// Restore base TESNPC state (formRace, headParts, faceDetails) on Player and MQ101 Spouses
		// back to their original plugin-loaded values so starting a New Game or loading a pre-mirror
		// / Vanilla Human save in the same Fallout 4 launch never inherits mutated headparts or
		// mismatched faceDetails (which causes brownface / missing eyebrows on Human Nate/Nora).
		auto restoreSnapshot = [](std::uint32_t a_formID, const BaseNpcSnapshot& a_snap) {
			auto* npc = RE::TESForm::GetFormByID<RE::TESNPC>(a_formID);
			if (!npc) return;
			SetAlternateHeadPartListNative(npc, nullptr, 0);
			if (a_snap.formRace) {
				npc->SetFormRace(a_snap.formRace);
			}
			npc->originalRace = a_snap.originalRace;
			if (npc->headRelatedData && a_snap.faceDetails) {
				npc->headRelatedData->faceDetails = a_snap.faceDetails;
			}
			// Only copy back in-place if the engine still owns the exact original buffer pointer
			// (guaranteed capacity >= a_snap.headParts.size()) so we never risk a buffer overrun.
			if (npc->headParts && npc->headParts == a_snap.origHeadPartsPtr && !a_snap.headParts.empty()) {
				const auto count = static_cast<std::int8_t>(a_snap.headParts.size());
				for (std::int8_t i = 0; i < count; ++i) {
					npc->headParts[i] = a_snap.headParts[static_cast<std::size_t>(i)];
				}
				npc->numHeadParts = count;
			}
		};
		restoreSnapshot(kPlayerNpcFormID, _origPlayerSnapshot);
		restoreSnapshot(kSpouseMaleNpcFormID, _origSpouseMaleSnapshot);
		restoreSnapshot(kSpouseFemaleNpcFormID, _origSpouseFemaleSnapshot);
		if (auto* pc = RE::PlayerCharacter::GetSingleton(); pc && _origPlayerSnapshot.formRace) {
			pc->charGenRace = _origPlayerSnapshot.formRace;
		}
	}

	void RacePicker::ClearPersistedSpecies()
	{
		std::scoped_lock lk(_mutex);
		_persistedPlayerRaceFormID = 0;
		_persistedSpouseRaceFormID = 0;
		_watchdogRetries = 0;
		F4SE::log::info("Cleared persisted AnthroCore cosave species guard");
	}

	void RacePicker::OnCosaveRevert(const F4SE::SerializationInterface*)
	{
		std::scoped_lock lk(_mutex);
		_persistedPlayerRaceFormID = 0;
		_persistedSpouseRaceFormID = 0;
		_watchdogPollTimer = 0.0f;
		_watchdogCooldown = 0.0f;
		_watchdogRetries = 0;
	}

	void RacePicker::OnCosaveSave(const F4SE::SerializationInterface* a_intfc)
	{
		if (!a_intfc) {
			return;
		}
		CosaveRaceRecordV1 rec{};
		{
			std::scoped_lock lk(_mutex);
			rec.playerRaceFormID = _persistedPlayerRaceFormID;
			rec.spouseRaceFormID = _persistedSpouseRaceFormID;
		}
		if (rec.playerRaceFormID == 0 && rec.spouseRaceFormID == 0) {
			return;
		}
		// Ensure Fallout 4's native .fos save keeps CHANGE_NPC_RACE set on Player even after
		// Power Armor exits (TESNPC::SwitchRace clears CHANGE_NPC_RACE when returning to originalRace).
		if (rec.playerRaceFormID != 0) {
			if (auto* player = RE::PlayerCharacter::GetSingleton()) {
				if (auto* npc = player->GetNPC(); npc && npc->formRace && npc->formRace->GetFormID() == rec.playerRaceFormID) {
					npc->AddChange(kChangeNpcRace);
				}
			}
		}
		if (!a_intfc->WriteRecord(kCosaveRecordRace, kCosaveVersionRace, &rec, sizeof(rec))) {
			F4SE::log::error("Failed to write AnthroCore RACE record to F4SE cosave");
		} else {
			F4SE::log::info(
				"Saved AnthroCore cosave species (player=0x{:08X}, spouse=0x{:08X})",
				rec.playerRaceFormID, rec.spouseRaceFormID);
		}
	}

	void RacePicker::OnCosaveLoad(const F4SE::SerializationInterface* a_intfc)
	{
		if (!a_intfc) {
			return;
		}
		std::uint32_t loadedPlayerID = 0;
		std::uint32_t loadedSpouseID = 0;

		std::uint32_t type = 0;
		std::uint32_t version = 0;
		std::uint32_t length = 0;
		while (a_intfc->GetNextRecordInfo(type, version, length)) {
			if (type == kCosaveRecordRace && version == kCosaveVersionRace && length == sizeof(CosaveRaceRecordV1)) {
				CosaveRaceRecordV1 rec{};
				if (a_intfc->ReadRecordData(&rec, sizeof(rec)) == sizeof(rec)) {
					if (rec.playerRaceFormID != 0) {
						if (auto resolved = a_intfc->ResolveFormID(rec.playerRaceFormID); resolved && *resolved != 0) {
							if (auto* race = RE::TESForm::GetFormByID<RE::TESRace>(*resolved)) {
								loadedPlayerID = race->GetFormID();
							} else {
								F4SE::log::warn("Cosave player race 0x{:08X} (resolved 0x{:08X}) no longer exists; ignoring", rec.playerRaceFormID, *resolved);
							}
						} else {
							F4SE::log::warn("Cosave player race 0x{:08X} plugin not loaded; ignoring", rec.playerRaceFormID);
						}
					}
					if (rec.spouseRaceFormID != 0) {
						if (auto resolved = a_intfc->ResolveFormID(rec.spouseRaceFormID); resolved && *resolved != 0) {
							if (auto* race = RE::TESForm::GetFormByID<RE::TESRace>(*resolved)) {
								loadedSpouseID = race->GetFormID();
							}
						}
					}
				}
			}
		}

		{
			std::scoped_lock lk(_mutex);
			_persistedPlayerRaceFormID = loadedPlayerID;
			_persistedSpouseRaceFormID = loadedSpouseID;
			_watchdogPollTimer = 0.0f;
			_watchdogCooldown = 0.25f;
			_watchdogRetries = 0;
		}
		if (loadedPlayerID != 0 || loadedSpouseID != 0) {
			F4SE::log::info(
				"Loaded AnthroCore cosave species (player=0x{:08X}, spouse=0x{:08X})",
				loadedPlayerID, loadedSpouseID);
		}
	}

	bool RacePicker::IsInMQ101MirrorWindow() const
	{
		const auto* mq101 = RE::TESForm::GetFormByID<RE::TESQuest>(kMQ101QuestFormID);
		if (!mq101 || mq101->currentStage >= kMQ101PostMirrorStageCutoff) {
			return false;
		}
		// Once MQ101PlayerScript::OnGetUp completes the bathroom mirror, it sets Tutorial stage 2025.
		// Checking this prevents re-triggering if the player saves/reloads in pre-war Sanctuary and runs slm.
		if (const auto* tut = RE::TESForm::GetFormByID<RE::TESQuest>(kTutorialQuestFormID)) {
			if (tut->currentStage >= kTutorialMirrorDoneStage) {
				return false;
			}
		}
		return true;
	}

	RE::BSEventNotifyControl RacePicker::ProcessEvent(
		const RE::MenuOpenCloseEvent& a_event,
		RE::BSTEventSource<RE::MenuOpenCloseEvent>*)
	{
		if (a_event.menuName == "MainMenu" && a_event.opening) {
			ShowConflictWarningIfNeeded();
			return RE::BSEventNotifyControl::kContinue;
		}

		if (a_event.menuName != "LooksMenu") {
			return RE::BSEventNotifyControl::kContinue;
		}

		std::scoped_lock lk(_mutex);

		// Always track our own reopened LooksMenu (both MQ101 and standalone Papyrus mode)
		// so camera & player controls are always restored even if EnableMirrorSpeciesPicker=false.
		if (_stage == Stage::kWaitForReopenedLooksMenuClose) {
			if (a_event.opening) {
				_reopenedLooksMenuOpened = true;
				_needsPostOpenCameraSnap = true;
			} else if (_reopenedLooksMenuOpened) {
				_needsPostOpenCameraSnap = false;
				_stage = Stage::kRestoreAfterReopenedLooksMenu;
				_delayTimer = 0.15f;
			}
			return RE::BSEventNotifyControl::kContinue;
		}

		const auto& reg = RaceRegistry::GetSingleton();
		if (!reg.GetConfig().enableMirrorSpeciesPicker || reg.GetRaceCount() == 0 || _pickerDisabledForLaunch) {
			return RE::BSEventNotifyControl::kContinue;
		}

		if (a_event.opening) {
			// Mirror #1 opening in MQ101 -> show blocking modal heads-up right over the mirror
			if (!_headsUpShownThisSession && _stage == Stage::kIdle && IsInMQ101MirrorWindow()) {
				_headsUpShownThisSession = true;
				_pendingMainThreadAction = [this]() { ShowMQ101MirrorHeadsUp(); };
			}
		} else {
			// Mirror #1 just closed -> capture mirror-facing anchor position/yaw before player moves,
			// then wait for MQ101PlayerScript::OnGetUp to finish unlocking MQ101EnableLayer!
			if (_headsUpShownThisSession && !_userSkippedMQ101 && _stage == Stage::kIdle) {
				if (auto* player = RE::PlayerCharacter::GetSingleton()) {
					_mirrorClosePos = player->data.location;
					_mirrorCloseYaw = player->data.angle.z;
					_hasMirrorCloseAnchor = true;
				}
				_stage = Stage::kWaitAfterMirrorClose;
				_mirrorExitElapsed = 0.0f;
				_mirrorPostClearTimer = 0.0f;
			}
		}
		return RE::BSEventNotifyControl::kContinue;
	}

	void RacePicker::OpenStandalonePlayerPicker()
	{
		if (RaceRegistry::GetSingleton().GetRaceCount() == 0) {
			return;
		}
		std::scoped_lock lk(_mutex);
		_standaloneMode = true;
		_reopenLooksMenuAfterSwap = true;
		_selectedPlayerRace = nullptr;
		_selectedSpouseRace = nullptr;
		_stage = Stage::kPickPlayerSpecies;
		_pendingMainThreadAction = [this]() { ShowSpeciesPage(false, 0); };
	}

	void RacePicker::UpdateOnMainThread(float a_delta)
	{
		std::function<void()> action;
		{
			std::scoped_lock lk(_mutex);
			if (_pendingMainThreadAction) {
				action = std::move(_pendingMainThreadAction);
			} else if (_stage == Stage::kWaitAfterMirrorClose) {
				// Wait until MQ101PlayerScript::OnGetUp(FaceGenSink) completes:
				// In vanilla Fallout 4, OnGetUp runs Utility.Wait(0.25) -> SetInCharGen(false) ->
				// RequestAutoSave() -> Utility.Wait(0.25) -> MQ101EnableLayer.EnablePlayerControls(...) ->
				// StopTrackingMirrorGenderSwitch() -> Tutorial.SetStage(2025) -> PrecacheCharGenClear().
				// Waiting for Tutorial >= 2025 (+0.15s) guarantees MQ101EnableLayer is unlocked before
				// our modal picker pauses game time; non-vanilla setups fall back to !inFurn && !inCharGen.
				_mirrorExitElapsed += a_delta;
				auto* player = RE::PlayerCharacter::GetSingleton();
				const bool inFurniture = (player && player->currentProcess)
					? static_cast<bool>(player->currentProcess->GetOccupiedFurniture())
					: false;
				const bool inCharGen = player ? (player->byCharGenFlag != 0) : false;
				const auto* tut = RE::TESForm::GetFormByID<RE::TESQuest>(kTutorialQuestFormID);
				const std::uint16_t tutStage = tut ? tut->currentStage : 0u;
				const bool tutorialMirrorDone = tutStage >= kTutorialMirrorDoneStage;

				if (tutorialMirrorDone || (!inFurniture && !inCharGen)) {
					_mirrorPostClearTimer += a_delta;
				} else {
					_mirrorPostClearTimer = 0.0f;
				}

				const float neededGrace = tutorialMirrorDone ? 0.05f : 1.25f;
				constexpr float kMaxMirrorWaitSec = 5.00f;
				if (_mirrorPostClearTimer >= neededGrace || _mirrorExitElapsed >= kMaxMirrorWaitSec) {
					const float elapsed = _mirrorExitElapsed;
					_stage = Stage::kPickPlayerSpecies;
					_standaloneMode = false;
					_reopenLooksMenuAfterSwap = true;
					action = [this, elapsed, inFurniture, inCharGen, tutStage]() {
						F4SE::log::info(
							"MQ101 mirror teardown complete (elapsed={:.2f}s, tutStage={}, inFurn={}, charGenFlag={}); opening species picker",
							elapsed, tutStage, inFurniture, inCharGen);
						ShowSpeciesPage(false, 0);
					};
				}
			} else if (_stage == Stage::kWaitFor3DReloadThenReframeCamera) {
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					if (_reopenLooksMenuAfterSwap) {
						_stage = Stage::kWaitForCameraSettleThenReopenLooksMenu;
						_delayTimer = 0.10f;
						action = [this]() { ReframePlayerAndCameraForLooksMenu(); };
					} else {
						_stage = _standaloneMode ? Stage::kIdle : Stage::kDoneForMQ101;
					}
				}
			} else if (_stage == Stage::kWaitForCameraSettleThenReopenLooksMenu) {
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					const bool reopen = _reopenLooksMenuAfterSwap;
					_reopenLooksMenuAfterSwap = false;
					if (reopen) {
						_stage = Stage::kWaitForReopenedLooksMenuClose;
						_reopenedLooksMenuOpened = false;
						_delayTimer = 5.0f;
						action = []() {
							F4SE::log::info("Reopening clean post-mirror LooksMenu (slm 14 1)");
							RE::Console::ExecuteCommand("slm 14 1");
						};
					} else {
						_stage = _standaloneMode ? Stage::kIdle : Stage::kDoneForMQ101;
					}
				}
			} else if (_stage == Stage::kWaitForReopenedLooksMenuClose) {
				if (_reopenedLooksMenuOpened && _needsPostOpenCameraSnap) {
					_needsPostOpenCameraSnap = false;
					action = [this]() { EnforceFrontCameraInLooksMenu(); };
				} else if (!_reopenedLooksMenuOpened) {
					// Safety fallback: if slm 14 1 somehow never opened LooksMenu within 5s,
					// restore camera & controls anyway so the player is never stuck.
					_delayTimer -= a_delta;
					if (_delayTimer <= 0.0f) {
						_stage = Stage::kRestoreAfterReopenedLooksMenu;
						_delayTimer = 0.0f;
					}
				}
			} else if (_stage == Stage::kRestoreAfterReopenedLooksMenu) {
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					_stage = _standaloneMode ? Stage::kIdle : Stage::kDoneForMQ101;
					action = [this]() { RestorePlayerControlsAndCamera(); };
				}
			}
		}

		if (action) {
			action();
		}

		TickRaceIntegrityWatchdog(a_delta);
	}

	void RacePicker::TickRaceIntegrityWatchdog(float a_delta)
	{
		if (a_delta <= 0.0f || a_delta > 0.5f) {
			return;
		}

		std::uint32_t expectedPlayerRaceID = 0;
		{
			std::scoped_lock lk(_mutex);
			if (_persistedPlayerRaceFormID == 0 ||
				(_stage != Stage::kIdle && _stage != Stage::kDoneForMQ101)) {
				return;
			}
			if (_watchdogCooldown > 0.0f) {
				_watchdogCooldown -= a_delta;
			}
			_watchdogPollTimer += a_delta;
			if (_watchdogPollTimer < 0.50f) {
				return;
			}
			_watchdogPollTimer = 0.0f;
			expectedPlayerRaceID = _persistedPlayerRaceFormID;
		}

		if (auto* ui = RE::UI::GetSingleton(); ui && ui->menuMode) {
			return;
		}

		auto* player = RE::PlayerCharacter::GetSingleton();
		if (!player || !player->Get3D()) {
			return;
		}

		auto* targetRace = RE::TESForm::GetFormByID<RE::TESRace>(expectedPlayerRaceID);
		auto* humanRace = RaceRegistry::GetSingleton().GetHumanRace();
		if (!targetRace || !humanRace || targetRace == humanRace) {
			std::scoped_lock lk(_mutex);
			_persistedPlayerRaceFormID = 0;
			return;
		}

		// Never swap Actor::race while inside Power Armor or transitioning through PowerArmorRace.
		// While inside Power Armor, Fallout 4 sets actor->race and npc->formRace to PowerArmorRace
		// and reads npc->originalRace on exit (TESNPC::SwitchRace(nullptr) -> originalRace).
		// Keeping originalRace & charGenRace pointed at targetRace makes PA exit restore natively.
		const bool inPA = RE::PowerArmor::ActorInPowerArmor(*player) ||
						  (player->race && player->race->GetFormID() == kPowerArmorRaceFormID);
		if (inPA) {
			if (auto* npc = player->GetNPC()) {
				if (!npc->originalRace || npc->originalRace == humanRace) {
					npc->originalRace = targetRace;
				}
			}
			if (!player->charGenRace || player->charGenRace == humanRace) {
				player->charGenRace = targetRace;
			}
			return;
		}

		if (player->race == targetRace) {
			if (auto* npc = player->GetNPC()) {
				if (npc->formRace == humanRace) {
					npc->SetFormRace(targetRace);
					npc->AddChange(kChangeNpcRace);
				}
				if (npc->originalRace != nullptr) {
					// Clear originalRace when outside PA so the next PA entry captures targetRace
					npc->originalRace = nullptr;
				}
			}
			if (player->charGenRace != targetRace) {
				player->charGenRace = targetRace;
			}
			std::scoped_lock lk(_mutex);
			_watchdogRetries = 0;
			return;
		}

		// Only auto-restore if player unexpectedly reverted to HumanRace (never fight active
		// third-party transformations like Werewolf/Robot/etc. while transformed).
		if (player->race != humanRace) {
			return;
		}

		{
			std::scoped_lock lk(_mutex);
			if (_watchdogCooldown > 0.0f || _watchdogRetries >= 3u) {
				return;
			}
			_watchdogCooldown = 3.0f;
			++_watchdogRetries;
		}

		F4SE::log::warn(
			"Detected unexpected revert of player race to HumanRace (actorRace=0x{:08X}, formRace=0x{:08X}); restoring {} while preserving FaceGen",
			player->race ? player->race->GetFormID() : 0u,
			(player->GetNPC() && player->GetNPC()->formRace) ? player->GetNPC()->formRace->GetFormID() : 0u,
			targetRace->formEditorID.c_str());
		ApplyRaceToActor(player, targetRace, true, false);
	}

	void RacePicker::ShowMQ101MirrorHeadsUp()
	{
		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!mgr) {
			return;
		}

		constexpr auto kHeader = "AnthroCore - Species Selection";
		constexpr auto kBody =
			"Appearing Human in the mirror right now is intentional.\n\n"
			"1. On this screen, ONLY select Male or Female and press DONE (do not sculpt your face yet).\n"
			"2. Immediately after closing the mirror, AnthroCore will ask for your species and your spouse's species, then reopen character customization for your chosen race.";

		auto* cb = new LambdaMessageCallback([this](std::uint8_t a_btn) {
			std::scoped_lock lk(_mutex);
			if (a_btn == 1) {
				_userSkippedMQ101 = true;
				_stage = Stage::kDoneForMQ101;
				F4SE::log::info("User chose Stay Human (Skip) at MQ101 mirror heads-up");
			}
		});

		mgr->Create(
			kHeader,
			kBody,
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			"Got It - Select Sex",
			"Stay Human (Skip)",
			nullptr,
			nullptr,
			true);
	}

	void RacePicker::ShowSpeciesPage(bool a_forSpouse, std::size_t a_pageIdx, bool a_forceFallbackPaging)
	{
		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!mgr) {
			return;
		}

		const auto& reg = RaceRegistry::GetSingleton();
		const auto& races = reg.GetAllRaces();

		// Build flat option list: index 0 = Human, 1..N = discovered playable custom races
		struct Option
		{
			std::string label;
			RE::TESRace* race;
		};
		std::vector<Option> opts;
		opts.reserve(races.size() + 1);
		opts.push_back({ "Human (Vanilla)", reg.GetHumanRace() });
		for (const auto& dr : races) {
			const char* nm = dr->race->GetFullName();
			std::string label = (nm && nm[0]) ? std::string(nm) : dr->edid;
			opts.push_back({ std::move(label), dr->race });
		}

		// Primary path: populate MessageBoxData::buttonText directly with up to 200 options
		// so Fallout 4's vanilla MessageBoxMenu.swf BSScrollingList smoothly scrolls through
		// all races (Mouse Wheel / Arrow Keys / W-S / Gamepad) with zero SWF overrides or hooks.
		// Fallback path: if queue expansion is skipped, button 3 acts as "Next Page" (3/page).
		struct PickerPayload
		{
			bool expanded{ false };
			std::vector<RE::TESRace*> expandedRaces;
			std::uint8_t expandedNextBtnIdx{ 255 };
			std::size_t expandedNextPage{ 0 };

			std::array<RE::TESRace*, 4> fallbackRaces{};
			std::uint8_t fallbackNextBtnIdx{ 255 };
			std::size_t fallbackNextPage{ 0 };
		};
		auto payload = std::make_shared<PickerPayload>();

		// Prepare expanded scrollable list slice (up to 200 items/page, well under uint8_t max)
		const bool expNeedsPaging = opts.size() > kMaxScrollableOptionsPerPage;
		const std::size_t expPerPage = kMaxScrollableOptionsPerPage;
		const std::size_t expTotalPages = (opts.size() + expPerPage - 1) / expPerPage;
		const std::size_t expPage = (expTotalPages > 0) ? (a_pageIdx % expTotalPages) : 0;
		const std::size_t expStart = expPage * expPerPage;

		std::vector<std::string> expandedLabels;
		if (!a_forceFallbackPaging) {
			for (std::size_t k = 0; k < expPerPage && (expStart + k) < opts.size(); ++k) {
				expandedLabels.push_back(opts[expStart + k].label);
				payload->expandedRaces.push_back(opts[expStart + k].race);
			}
			if (expNeedsPaging) {
				payload->expandedNextBtnIdx = static_cast<std::uint8_t>(expandedLabels.size());
				payload->expandedNextPage = (expPage + 1) % expTotalPages;
				expandedLabels.push_back(fmt::format("Next Page ({}/{})", payload->expandedNextPage + 1, expTotalPages));
			}
		}

		// Prepare 4-button initial / fallback layout passed to MessageMenuManager::Create()
		std::array<std::string, 4> initLabels;
		std::size_t initCount = 0;
		if (!a_forceFallbackPaging && expandedLabels.size() <= 4u) {
			// Directly fits in <=4 buttons (including e.g. last page of a >200-race expanded list)
			payload->expanded = true;
			for (std::size_t k = 0; k < expandedLabels.size(); ++k) {
				initLabels[initCount++] = expandedLabels[k];
			}
		} else {
			const bool fbNeedsPaging = opts.size() > 4u;
			const std::size_t fbPerPage = fbNeedsPaging ? 3u : 4u;
			const std::size_t fbTotalPages = (opts.size() + fbPerPage - 1) / fbPerPage;
			const std::size_t fbPage = (fbTotalPages > 0) ? (a_pageIdx % fbTotalPages) : 0;
			const std::size_t fbStart = fbPage * fbPerPage;
			for (std::size_t k = 0; k < fbPerPage && (fbStart + k) < opts.size(); ++k) {
				initLabels[initCount] = opts[fbStart + k].label;
				payload->fallbackRaces[initCount] = opts[fbStart + k].race;
				++initCount;
			}
			if (fbNeedsPaging) {
				payload->fallbackNextBtnIdx = static_cast<std::uint8_t>(initCount);
				payload->fallbackNextPage = (fbPage + 1) % fbTotalPages;
				initLabels[initCount] = fmt::format("Next Page ({}/{})", payload->fallbackNextPage + 1, fbTotalPages);
				++initCount;
			}
		}

		auto* player = RE::PlayerCharacter::GetSingleton();
		const bool playerIsFemale = (player && player->GetNPC()) ? (player->GetNPC()->GetSex() == 1) : false;
		const char* whoLabel = a_forSpouse
			? (playerIsFemale ? "Nate (Spouse)" : "Nora (Spouse)")
			: (playerIsFemale ? "Nora (You)" : "Nate (You)");

		const std::string header = fmt::format("AnthroCore - Select {} Species", whoLabel);
		const std::string scrollHint = (!a_forceFallbackPaging && opts.size() > 5u)
			? fmt::format(" ({} species - Scroll with Mouse Wheel, Arrow Keys, or D-Pad)", opts.size())
			: fmt::format(" ({} species)", opts.size());
		const std::string body = a_forSpouse
			? fmt::format("Choose the species for {}{}.", whoLabel, scrollHint)
			: fmt::format("Choose the species for {}{}.\nCharacter customization will reopen right after.", whoLabel, scrollHint);

		auto* cb = new LambdaMessageCallback([this, a_forSpouse, payload](std::uint8_t a_btn) {
			std::scoped_lock lk(_mutex);
			RE::TESRace* picked = nullptr;
			if (payload->expanded) {
				if (a_btn == payload->expandedNextBtnIdx) {
					const std::size_t nextPage = payload->expandedNextPage;
					_pendingMainThreadAction = [this, a_forSpouse, nextPage]() {
						ShowSpeciesPage(a_forSpouse, nextPage, false);
					};
					return;
				}
				if (a_btn < payload->expandedRaces.size()) {
					picked = payload->expandedRaces[a_btn];
				}
			} else {
				if (a_btn == payload->fallbackNextBtnIdx) {
					const std::size_t nextPage = payload->fallbackNextPage;
					_pendingMainThreadAction = [this, a_forSpouse, nextPage]() {
						ShowSpeciesPage(a_forSpouse, nextPage, true);
					};
					return;
				}
				if (a_btn < 4u) {
					picked = payload->fallbackRaces[a_btn];
				}
			}

			if (!a_forSpouse) {
				_selectedPlayerRace = picked;
				if (_standaloneMode) {
					_pendingMainThreadAction = [this]() { ApplyChosenSpecies(); };
				} else {
					_stage = Stage::kPickSpouseSpecies;
					_pendingMainThreadAction = [this]() { ShowSpeciesPage(true, 0); };
				}
			} else {
				_selectedSpouseRace = picked;
				_pendingMainThreadAction = [this]() { ApplyChosenSpecies(); };
			}
		});

		mgr->Create(
			header.c_str(),
			body.c_str(),
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			initCount > 0 ? initLabels[0].c_str() : nullptr,
			initCount > 1 ? initLabels[1].c_str() : nullptr,
			initCount > 2 ? initLabels[2].c_str() : nullptr,
			initCount > 3 ? initLabels[3].c_str() : nullptr,
			true);

		if (!a_forceFallbackPaging && expandedLabels.size() > 4u) {
			if (TryExpandQueuedMessageBox(mgr, cb, expandedLabels)) {
				payload->expanded = true;
			}
		}
	}

	RE::Actor* RacePicker::FindLiveMQ101Spouse(bool a_playerIsFemale) const
	{
		const std::uint32_t targetBaseID = a_playerIsFemale ? kSpouseMaleNpcFormID : kSpouseFemaleNpcFormID;
		auto* pl = RE::ProcessLists::GetSingleton();
		if (!pl) {
			return nullptr;
		}
		for (const auto& handle : pl->highActorHandles) {
			auto ptr = handle.get();
			auto* actor = ptr.get();
			if (!actor || !actor->GetNPC()) continue;
			if (actor->GetNPC()->GetFormID() == targetBaseID) {
				return actor;
			}
		}
		return nullptr;
	}

	void RacePicker::ApplyRaceToActor(RE::Actor* a_actor, RE::TESRace* a_targetRace, bool a_isPlayer, bool a_resetFaceGen)
	{
		if (!a_actor || !a_targetRace) {
			return;
		}
		auto* npc = a_actor->GetNPC();
		auto* pc = a_isPlayer ? RE::PlayerCharacter::GetSingleton() : nullptr;

		if (a_actor->race == a_targetRace && (!npc || npc->formRace == a_targetRace)) {
			if (npc) {
				npc->originalRace = nullptr;
				npc->AddChange(kChangeNpcRace);
			}
			if (pc) {
				pc->charGenRace = a_targetRace;
			}
			return;
		}

		if (a_resetFaceGen && npc) {
			AlignNpcHeadPartsToRace(npc, a_targetRace);
		}

		// Set charGenRace before Actor::SwitchRace so TESNPC::SwitchRace sees apRace == charGenRace,
		// clears AlternateHeadPartList cleanly (instead of building a merged overlay), and clears
		// stale ExtraRaceData on the player.
		if (pc) {
			pc->charGenRace = a_targetRace;
		}

		// If base formRace was already desynced to targetRace while Actor::race reverted,
		// momentarily align formRace to Actor::race so TESNPC::SwitchRace does not early-out.
		if (npc && npc->formRace == a_targetRace && a_actor->race != a_targetRace) {
			npc->SetFormRace(a_actor->race);
		}

		// Invoke Bethesda's native Actor::SwitchRace synchronously so Actor::race (0x418),
		// TESNPC::formRace, CHANGE_NPC_RACE, racial spells/AVs, AttackData, BipedAnim, and
		// TESSwitchRaceCompleteEvent all update cleanly on this exact frame.
		SwitchActorRaceNative(a_actor, a_targetRace, a_isPlayer);

		if (npc) {
			if (npc->formRace != a_targetRace) {
				npc->SetFormRace(a_targetRace);
			}
			// Clear originalRace so the chosen species becomes the actor's true permanent race
			// (Power Armor entry will then save targetRace into originalRace and exit back to it).
			npc->originalRace = nullptr;
			npc->AddChange(kChangeNpcRace);
			if (a_resetFaceGen) {
				npc->AddChange(kChangeNpcFace);
				AlignNpcHeadPartsToRace(npc, a_targetRace);
			}
		}
		if (pc) {
			pc->charGenRace = a_targetRace;
		}

		F4SE::log::info(
			"Switched species on 0x{:08X} -> {} (actorRace=0x{:08X}, formRace=0x{:08X}, origRace=0x{:08X}, charGenRace=0x{:08X})",
			a_actor->GetFormID(),
			a_targetRace->formEditorID.c_str(),
			a_actor->race ? a_actor->race->GetFormID() : 0u,
			(npc && npc->formRace) ? npc->formRace->GetFormID() : 0u,
			(npc && npc->originalRace) ? npc->originalRace->GetFormID() : 0u,
			(pc && pc->charGenRace) ? pc->charGenRace->GetFormID() : 0u);

		a_actor->Reset3D(true, 0, true, 0);
		if (a_resetFaceGen) {
			VerifyNpcHeadPartsForRace(a_actor, a_targetRace, "post-setrace");
		}
	}

	void RacePicker::ApplyChosenSpecies()
	{
		auto* player = RE::PlayerCharacter::GetSingleton();
		if (!player) {
			return;
		}

		RE::TESRace* pRace = nullptr;
		RE::TESRace* sRace = nullptr;
		bool standalone = false;
		auto* humanRace = RaceRegistry::GetSingleton().GetHumanRace();
		{
			std::scoped_lock lk(_mutex);
			pRace = _selectedPlayerRace;
			sRace = _selectedSpouseRace;
			standalone = _standaloneMode;

			// Record chosen species for F4SE cosave + Power Armor exit watchdog
			// (picking Human (Vanilla) clears persistence cleanly).
			if (pRace) {
				_persistedPlayerRaceFormID = (pRace != humanRace) ? pRace->GetFormID() : 0u;
				_watchdogRetries = 0;
				_watchdogCooldown = 1.5f;
			}
			if (!standalone && sRace) {
				_persistedSpouseRaceFormID = (sRace != humanRace) ? sRace->GetFormID() : 0u;
			}
		}

		const bool playerIsFemale = player->GetNPC() ? (player->GetNPC()->GetSex() == 1) : false;

		if (pRace) {
			ApplyRaceToActor(player, pRace, true, true);
		}
		if (!standalone && sRace) {
			if (auto* spouseActor = FindLiveMQ101Spouse(playerIsFemale)) {
				ApplyRaceToActor(spouseActor, sRace, false, true);
			} else {
				// Fallback: update base NPC record directly if spouse actor isn't in high process
				const std::uint32_t baseID = playerIsFemale ? kSpouseMaleNpcFormID : kSpouseFemaleNpcFormID;
				if (auto* spouseNpc = RE::TESForm::GetFormByID<RE::TESNPC>(baseID)) {
					spouseNpc->SetFormRace(sRace);
					spouseNpc->originalRace = nullptr;
					spouseNpc->AddChange(kChangeNpcRace);
					spouseNpc->AddChange(kChangeNpcFace);
					AlignNpcHeadPartsToRace(spouseNpc, sRace);
					F4SE::log::info("Updated spouse base NPC 0x{:08X} -> {}", baseID, sRace->formEditorID.c_str());
				}
			}
		}

		// Hold player movement/look input during the ~0.30s swap -> camera reframe -> slm gap
		// so the player can't sidestep into a wall or yank pitch before LooksMenu opens.
		// Always released in EnforceFrontCameraInLooksMenu(), RestorePlayerControlsAndCamera(),
		// and ResetSessionState().
		bool lockInput = false;
		{
			std::scoped_lock lk(_mutex);
			_stage = Stage::kWaitFor3DReloadThenReframeCamera;
			_delayTimer = 0.35f;
			if (_reopenLooksMenuAfterSwap) {
				_transitionInputLocked = true;
				lockInput = true;
			}
		}
		if (lockInput) {
			if (auto* pc = RE::PlayerControls::GetSingleton()) {
				pc->blockPlayerInput = true;
			}
		}
	}

	void RacePicker::CenterShoulderOffsetForLooksMenu()
	{
		if (auto* s = FindIniSetting("fOverShoulderPosX:Camera"sv)) {
			float prev = 0.0f;
			bool savedNow = false;
			{
				std::scoped_lock lk(_mutex);
				if (!_hasSavedOverShoulderX) {
					_savedOverShoulderX = s->GetFloat();
					_hasSavedOverShoulderX = true;
					savedNow = true;
				}
				prev = _savedOverShoulderX;
			}
			s->SetFloat(0.0f);
			if (savedNow) {
				F4SE::log::info("Centered LooksMenu camera (fOverShoulderPosX: {:.1f} -> 0.0)", prev);
			}
		}
		// Fallout 4's animated Camera3rd skeleton bone carries a baked-in over-the-right-shoulder
		// offset even when fOverShoulderPosX == 0. Temporarily disabling bApplyCameraNodeAnimations
		// centers the character horizontally during our reopened LooksMenu.
		if (auto* anim = FindIniSetting("bApplyCameraNodeAnimations:Camera"sv)) {
			bool prev = true;
			bool savedNow = false;
			{
				std::scoped_lock lk(_mutex);
				if (!_hasSavedCamNodeAnims) {
					_savedCamNodeAnims = anim->GetBinary();
					_hasSavedCamNodeAnims = true;
					savedNow = true;
				}
				prev = _savedCamNodeAnims;
			}
			anim->SetBinary(false);
			if (savedNow) {
				F4SE::log::info("Disabled bApplyCameraNodeAnimations for centered LooksMenu (prev={})", prev);
			}
		}
	}

	void RacePicker::RestoreShoulderOffsetAfterLooksMenu()
	{
		float restoreX = 0.0f;
		bool shouldRestoreX = false;
		bool restoreAnim = true;
		bool shouldRestoreAnim = false;
		{
			std::scoped_lock lk(_mutex);
			if (_hasSavedOverShoulderX) {
				restoreX = _savedOverShoulderX;
				_hasSavedOverShoulderX = false;
				shouldRestoreX = true;
			}
			if (_hasSavedCamNodeAnims) {
				restoreAnim = _savedCamNodeAnims;
				_hasSavedCamNodeAnims = false;
				shouldRestoreAnim = true;
			}
		}
		if (shouldRestoreX) {
			if (auto* s = FindIniSetting("fOverShoulderPosX:Camera"sv)) {
				s->SetFloat(restoreX);
				F4SE::log::info("Restored fOverShoulderPosX -> {:.1f}", restoreX);
			}
		}
		if (shouldRestoreAnim) {
			if (auto* anim = FindIniSetting("bApplyCameraNodeAnimations:Camera"sv)) {
				anim->SetBinary(restoreAnim);
				F4SE::log::info("Restored bApplyCameraNodeAnimations -> {}", restoreAnim);
			}
		}
	}

	void RacePicker::ReframePlayerAndCameraForLooksMenu()
	{
		auto* player = RE::PlayerCharacter::GetSingleton();
		if (!player) {
			return;
		}

		// Final pre-customization headpart audit so no stray Human/extra parts survive into LooksMenu
		if (_selectedPlayerRace) {
			VerifyNpcHeadPartsForRace(player, _selectedPlayerRace, "pre-LooksMenu");
		}

		// In MQ101 right after Mirror #1 closes, ensure the player has ~60u of unobstructed
		// clearance behind the mirror anchor (accounting for any distance OnGetUp already stepped
		// back so we never push them into the back bathroom wall), facing squarely toward the mirror.
		if (!_standaloneMode) {
			const RE::NiPoint3 curPos = player->data.location;
			const float anchorYaw = _hasMirrorCloseAnchor ? _mirrorCloseYaw : player->data.angle.z;
			const float backX = -std::sin(anchorYaw);
			const float backY = -std::cos(anchorYaw);

			constexpr float kTargetClearanceFromMirror = 72.0f;
			constexpr float kMaxExtraStep = 55.0f;
			float extraStep = kMaxExtraStep;
			if (_hasMirrorCloseAnchor) {
				const float alreadyBack =
					(curPos.x - _mirrorClosePos.x) * backX +
					(curPos.y - _mirrorClosePos.y) * backY;
				extraStep = std::clamp(kTargetClearanceFromMirror - alreadyBack, 0.0f, kMaxExtraStep);
			}

			RE::NiPoint3 newPos = curPos;
			if (extraStep > 1.0f) {
				newPos.x += backX * extraStep;
				newPos.y += backY * extraStep;
				player->SetPosition(newPos, true);
			}
			player->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, anchorYaw });
			F4SE::log::info(
				"Positioned player for post-mirror LooksMenu (extraStep={:.1f}u): ({:.1f},{:.1f},{:.1f}) -> ({:.1f},{:.1f},{:.1f}) yaw={:.2f}",
				extraStep, curPos.x, curPos.y, curPos.z, newPos.x, newPos.y, newPos.z, anchorYaw);
		}

		// Temporarily zero fOverShoulderPosX:Camera so the character sits dead-center instead of
		// pushed to the left third of the screen by Fallout 4's over-the-right-shoulder offset.
		CenterShoulderOffsetForLooksMenu();

		// Force PlayerCamera cleanly out of 1st person into 3rd person, directly facing the
		// player's front (world yaw = playerYaw + pi) so LooksMenu frames head & shoulders cleanly.
		if (auto* cam = RE::PlayerCamera::GetSingleton()) {
			auto tp = cam->GetState<RE::ThirdPersonState>();
			if (tp) {
				const float playerYaw = player->data.angle.z;
				cam->SetState(tp.get());
				SnapThirdPersonCameraToFacePlayer(cam, tp.get(), playerYaw);
				F4SE::log::info(
					"Switched PlayerCamera to k3rdPerson front-facing framing (playerYaw={:.2f}, targetFront={:.2f}, freeRot=({:.2f},{:.2f}), curYaw={:.2f}, heading={:.2f})",
					playerYaw, Wrap2Pi(playerYaw + kPi),
					tp->freeRotation.x, tp->freeRotation.y, tp->currentYaw, cam->heading);
			}
		}
	}

	void RacePicker::EnforceFrontCameraInLooksMenu()
	{
		// Release the brief swap-to-SLM transition lock now that LooksMenu owns input
		bool releaseLock = false;
		{
			std::scoped_lock lk(_mutex);
			releaseLock = _transitionInputLocked;
			_transitionInputLocked = false;
		}
		if (releaseLock) {
			if (auto* pc = RE::PlayerControls::GetSingleton()) {
				pc->blockPlayerInput = false;
			}
		}

		CenterShoulderOffsetForLooksMenu();

		auto* cam = RE::PlayerCamera::GetSingleton();
		auto* player = RE::PlayerCharacter::GetSingleton();
		if (!cam || !player) {
			return;
		}
		const auto curStateId = cam->currentState ? static_cast<std::uint32_t>(cam->currentState->id.underlying()) : 999u;
		auto tp = cam->GetState<RE::ThirdPersonState>();
		if (!tp) {
			return;
		}
		const float playerYaw = player->data.angle.z;
		// Only re-level vertical pitch if something actually tilted it (avoid redundant 3D snap)
		if (std::fabs(player->data.angle.x) > 0.01f) {
			player->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, playerYaw });
		}
		if (curStateId == static_cast<std::uint32_t>(RE::CameraStates::k3rdPerson)) {
			SnapThirdPersonCameraToFacePlayer(cam, tp.get(), playerYaw);
		}
		F4SE::log::info(
			"Post-LooksMenu-open camera check (stateId={}, playerYaw={:.2f}, curYaw={:.2f}, heading={:.2f}, tgtSh=({:.1f},{:.1f},{:.1f}), curSh=({:.1f},{:.1f},{:.1f}), rootOff=({:.1f},{:.1f},{:.1f}))",
			curStateId, playerYaw, tp->currentYaw, cam->heading,
			tp->targetShoulderOffset.x, tp->targetShoulderOffset.y, tp->targetShoulderOffset.z,
			tp->currentShoulderOffset.x, tp->currentShoulderOffset.y, tp->currentShoulderOffset.z,
			tp->rootOffset.x, tp->rootOffset.y, tp->rootOffset.z);
	}

	void RacePicker::RestorePlayerControlsAndCamera()
	{
		{
			std::scoped_lock lk(_mutex);
			_transitionInputLocked = false;
		}
		RestoreShoulderOffsetAfterLooksMenu();
		// Release animator/free-rotation mode on 3rd-person camera so normal movement/look/POV resumes cleanly
		if (auto* cam = RE::PlayerCamera::GetSingleton()) {
			if (auto tp = cam->GetState<RE::ThirdPersonState>()) {
				tp->animatorMode = false;
				tp->freeRotationEnabled = false;
				tp->SetFreeRotationMode(false, true);
				tp->freeRotation = RE::NiPoint2{ 0.0f, 0.0f };
				tp->targetZoomOffset = 0.0f;
				tp->currentZoomOffset = 0.0f;
			}
		}

		bool wasBlocked = false;
		if (auto* pc = RE::PlayerControls::GetSingleton()) {
			wasBlocked = pc->blockPlayerInput;
			pc->blockPlayerInput = false;
		}
		if (auto* cm = RE::ControlMap::GetSingleton()) {
			cm->SetIgnoreKeyboardMouse(false);
		}

		std::int8_t prevCharGen = 0;
		bool prevInLooksMenu = false;
		if (auto* player = RE::PlayerCharacter::GetSingleton()) {
			prevCharGen = player->byCharGenFlag;
			prevInLooksMenu = player->inLooksMenu;
			if (player->byCharGenFlag != 0) {
				player->byCharGenFlag = 0;
			}
		}

		// Re-enable player controls via native console command so movement/look/camera/activate
		// are guaranteed unlocked after the reopened LooksMenu (`slm 14 1`) closes.
		RE::Console::ExecuteCommand("EnablePlayerControls");

		F4SE::log::info(
			"Restored player controls & camera after reopened LooksMenu (prevBlockInput={}, prevCharGen={}, prevInLooksMenu={})",
			wasBlocked, static_cast<int>(prevCharGen), prevInLooksMenu);
	}
}
