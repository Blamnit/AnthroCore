#include "RacePicker.h"

namespace AnthroCore
{
	namespace
	{
		constexpr std::uint32_t kPlayerNpcFormID = 0x00000007u;
		constexpr std::uint32_t kMQ101QuestFormID = 0x0001ED86u;
		constexpr std::uint32_t kSpouseMaleNpcFormID = 0x000A7D34u;
		constexpr std::uint32_t kSpouseFemaleNpcFormID = 0x000A7D35u;
		constexpr std::uint16_t kMQ101PostMirrorStageCutoff = 35u;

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

		// Safely replaces existing headpart slots in-place (zero Bethesda-heap reallocation)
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

			// Map first valid default BGSHeadPart per HeadPartType from the target race
			std::unordered_map<std::int32_t, RE::BGSHeadPart*> defaultsByType;
			for (auto* hp : *frd->headParts) {
				if (!hp) continue;
				const auto t = static_cast<std::int32_t>(hp->type.underlying());
				if (!defaultsByType.contains(t)) {
					defaultsByType.emplace(t, hp);
				}
			}

			// Replace NPC's existing headparts in-place matching each slot's HeadPartType
			if (a_npc->headParts && a_npc->numHeadParts > 0) {
				for (std::int8_t i = 0; i < a_npc->numHeadParts; ++i) {
					auto* cur = a_npc->headParts[i];
					if (!cur) continue;
					const auto t = static_cast<std::int32_t>(cur->type.underlying());
					if (const auto it = defaultsByType.find(t); it != defaultsByType.end()) {
						a_npc->headParts[i] = it->second;
					}
				}
			}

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
		std::scoped_lock lk(_mutex);
		_stage = Stage::kIdle;
		_headsUpShownThisSession = false;
		_userSkippedMQ101 = false;
		_standaloneMode = false;
		_reopenLooksMenuAfterSwap = false;
		_delayTimer = 0.0f;
		_selectedPlayerRace = nullptr;
		_selectedSpouseRace = nullptr;
		_pendingMainThreadAction = nullptr;
	}

	bool RacePicker::IsInMQ101MirrorWindow() const
	{
		const auto* mq101 = RE::TESForm::GetFormByID<RE::TESQuest>(kMQ101QuestFormID);
		if (!mq101) {
			return false;
		}
		return mq101->currentStage < kMQ101PostMirrorStageCutoff;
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

		const auto& reg = RaceRegistry::GetSingleton();
		if (!reg.GetConfig().enableMirrorSpeciesPicker || reg.GetRaceCount() == 0) {
			return RE::BSEventNotifyControl::kContinue;
		}

		std::scoped_lock lk(_mutex);
		if (_pickerDisabledForLaunch) {
			return RE::BSEventNotifyControl::kContinue;
		}
		if (a_event.opening) {
			// Mirror #1 opening in MQ101 -> show blocking modal heads-up right over the mirror
			if (!_headsUpShownThisSession && _stage == Stage::kIdle && IsInMQ101MirrorWindow()) {
				_headsUpShownThisSession = true;
				_pendingMainThreadAction = [this]() { ShowMQ101MirrorHeadsUp(); };
			}
		} else {
			// Mirror #1 just closed -> wait 0.25s for MQ101PlayerScript to lock ActiveSpouse &
			// tear down TrackMirrorGenderSwitch, then prompt for Player + Spouse species!
			if (_headsUpShownThisSession && !_userSkippedMQ101 && _stage == Stage::kIdle) {
				_stage = Stage::kWaitAfterMirrorClose;
				_delayTimer = 0.25f;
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
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					_stage = Stage::kPickPlayerSpecies;
					_standaloneMode = false;
					_reopenLooksMenuAfterSwap = true;
					action = [this]() { ShowSpeciesPage(false, 0); };
				}
			} else if (_stage == Stage::kWaitFor3DReloadThenReframeCamera) {
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					if (_reopenLooksMenuAfterSwap) {
						_stage = Stage::kWaitForCameraSettleThenReopenLooksMenu;
						_delayTimer = 0.25f;
						action = [this]() { ReframePlayerAndCameraForLooksMenu(); };
					} else {
						_stage = _standaloneMode ? Stage::kIdle : Stage::kDoneForMQ101;
					}
				}
			} else if (_stage == Stage::kWaitForCameraSettleThenReopenLooksMenu) {
				_delayTimer -= a_delta;
				if (_delayTimer <= 0.0f) {
					_stage = _standaloneMode ? Stage::kIdle : Stage::kDoneForMQ101;
					const bool reopen = _reopenLooksMenuAfterSwap;
					_reopenLooksMenuAfterSwap = false;
					if (reopen) {
						action = []() {
							F4SE::log::info("Reopening clean post-mirror LooksMenu (slm 14 1)");
							RE::Console::ExecuteCommand("slm 14 1");
						};
					}
				}
			}
		}

		if (action) {
			action();
		}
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

	void RacePicker::ShowSpeciesPage(bool a_forSpouse, std::size_t a_pageIdx)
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

		// Native MessageMenuManager::Create supports up to 4 buttons:
		// Show up to 3 races per page when pagination is needed, else up to 4 directly.
		const bool needsPaging = opts.size() > 4;
		const std::size_t perPage = needsPaging ? 3u : 4u;
		const std::size_t totalPages = (opts.size() + perPage - 1) / perPage;
		const std::size_t page = (totalPages > 0) ? (a_pageIdx % totalPages) : 0;
		const std::size_t startIdx = page * perPage;

		std::array<std::string, 4> btnLabels;
		std::array<RE::TESRace*, 4> btnRaces{};
		std::uint8_t nextBtnIdx = 255;
		std::size_t btnCount = 0;

		for (std::size_t k = 0; k < perPage && (startIdx + k) < opts.size(); ++k) {
			btnLabels[btnCount] = opts[startIdx + k].label;
			btnRaces[btnCount] = opts[startIdx + k].race;
			++btnCount;
		}
		if (needsPaging) {
			nextBtnIdx = static_cast<std::uint8_t>(btnCount);
			btnLabels[btnCount] = fmt::format("Next Page ({}/{})", ((page + 1) % totalPages) + 1, totalPages);
			++btnCount;
		}

		auto* player = RE::PlayerCharacter::GetSingleton();
		const bool playerIsFemale = (player && player->GetNPC()) ? (player->GetNPC()->GetSex() == 1) : false;
		const char* whoLabel = a_forSpouse
			? (playerIsFemale ? "Nate (Spouse)" : "Nora (Spouse)")
			: (playerIsFemale ? "Nora (You)" : "Nate (You)");

		const std::string header = a_forSpouse
			? fmt::format("AnthroCore - Select {} Species", whoLabel)
			: fmt::format("AnthroCore - Select {} Species", whoLabel);
		const std::string body = a_forSpouse
			? fmt::format("Choose the species for {} (Page {}/{}).", whoLabel, page + 1, totalPages)
			: fmt::format("Choose the species for {} (Page {}/{}).\nCharacter customization will reopen right after.", whoLabel, page + 1, totalPages);

		auto* cb = new LambdaMessageCallback([this, a_forSpouse, page, totalPages, nextBtnIdx, btnRaces](std::uint8_t a_btn) {
			std::scoped_lock lk(_mutex);
			if (a_btn == nextBtnIdx) {
				const std::size_t nextPage = (page + 1) % totalPages;
				_pendingMainThreadAction = [this, a_forSpouse, nextPage]() {
					ShowSpeciesPage(a_forSpouse, nextPage);
				};
				return;
			}
			RE::TESRace* picked = (a_btn < 4) ? btnRaces[a_btn] : nullptr;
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
			btnCount > 0 ? btnLabels[0].c_str() : nullptr,
			btnCount > 1 ? btnLabels[1].c_str() : nullptr,
			btnCount > 2 ? btnLabels[2].c_str() : nullptr,
			btnCount > 3 ? btnLabels[3].c_str() : nullptr,
			true);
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

	void RacePicker::ApplyRaceToActor(RE::Actor* a_actor, RE::TESRace* a_targetRace, bool a_isPlayer)
	{
		if (!a_actor || !a_targetRace) {
			return;
		}
		if (a_actor->race == a_targetRace) {
			return;
		}

		const char* edid = a_targetRace->formEditorID.c_str();
		if (!edid || !edid[0]) {
			return;
		}

		if (auto* npc = a_actor->GetNPC()) {
			AlignNpcHeadPartsToRace(npc, a_targetRace);
		}

		// Execute Bethesda's native SetRace command so skeleton, SkinNaked, BipedAnim,
		// ActorValues, and TESSwitchRaceCompleteEvent all update cleanly.
		const std::string cmd = a_isPlayer
			? fmt::format("player.setrace {}", edid)
			: fmt::format("{:08X}.setrace {}", a_actor->GetFormID(), edid);
		F4SE::log::info("Applying species swap: {}", cmd);
		RE::Console::ExecuteCommand(cmd.c_str());

		if (auto* npc = a_actor->GetNPC()) {
			AlignNpcHeadPartsToRace(npc, a_targetRace);
		}
		a_actor->Reset3D(true, 0, true, 0);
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
		{
			std::scoped_lock lk(_mutex);
			pRace = _selectedPlayerRace;
			sRace = _selectedSpouseRace;
			standalone = _standaloneMode;
		}

		const bool playerIsFemale = player->GetNPC() ? (player->GetNPC()->GetSex() == 1) : false;

		if (pRace) {
			ApplyRaceToActor(player, pRace, true);
		}
		if (!standalone && sRace) {
			if (auto* spouseActor = FindLiveMQ101Spouse(playerIsFemale)) {
				ApplyRaceToActor(spouseActor, sRace, false);
			} else {
				// Fallback: update base NPC record directly if spouse actor isn't in high process
				const std::uint32_t baseID = playerIsFemale ? kSpouseMaleNpcFormID : kSpouseFemaleNpcFormID;
				if (auto* spouseNpc = RE::TESForm::GetFormByID<RE::TESNPC>(baseID)) {
					spouseNpc->SetFormRace(sRace);
					AlignNpcHeadPartsToRace(spouseNpc, sRace);
					F4SE::log::info("Updated spouse base NPC 0x{:08X} -> {}", baseID, sRace->formEditorID.c_str());
				}
			}
		}

		std::scoped_lock lk(_mutex);
		_stage = Stage::kWaitFor3DReloadThenReframeCamera;
		_delayTimer = 0.35f;
	}

	void RacePicker::ReframePlayerAndCameraForLooksMenu()
	{
		auto* player = RE::PlayerCharacter::GetSingleton();
		if (!player) {
			return;
		}

		// In MQ101 right after Mirror #1 closes, the player is nose-to-glass against the
		// bathroom mirror in 1st person. Step ~70 units backwards (staying facing the bright
		// CharGen mirror lights) so the 3rd-person LooksMenu camera has unobstructed room in
		// front of the player's face!
		if (!_standaloneMode) {
			const float yaw = player->data.angle.z;
			const RE::NiPoint3 oldPos = player->data.location;
			RE::NiPoint3 newPos = oldPos;
			constexpr float kStepBackUnits = 70.0f;
			newPos.x -= std::sin(yaw) * kStepBackUnits;
			newPos.y -= std::cos(yaw) * kStepBackUnits;

			player->SetPosition(newPos, true);
			player->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, yaw });
			F4SE::log::info(
				"Stepped player back {:.1f}u from mirror: ({:.1f},{:.1f},{:.1f}) -> ({:.1f},{:.1f},{:.1f}) yaw={:.2f}",
				kStepBackUnits, oldPos.x, oldPos.y, oldPos.z, newPos.x, newPos.y, newPos.z, yaw);
		}

		// Force PlayerCamera cleanly out of 1st person into 3rd person, orbiting directly in front
		// of the player's face so LooksMenu frames the head & shoulders cleanly.
		if (auto* cam = RE::PlayerCamera::GetSingleton()) {
			auto tp = cam->GetState<RE::ThirdPersonState>();
			if (tp) {
				cam->SetState(tp.get());
				tp->show3rdPersonModel = true;
				tp->SetFreeRotationMode(true, false);
				tp->freeRotation = RE::NiPoint2{ 3.14159265f, 0.0f };
				tp->targetYaw = 0.0f;
				tp->currentYaw = 0.0f;
				tp->targetZoomOffset = -0.35f;
				tp->currentZoomOffset = -0.35f;
				tp->cameraHeightAdjust = 0.0f;
				F4SE::log::info("Switched PlayerCamera to k3rdPerson front-facing framing before LooksMenu");
			}
		}
	}
}
