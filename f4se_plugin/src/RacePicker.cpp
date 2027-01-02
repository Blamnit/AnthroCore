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

		// Native Fallout 4 Actor::StopMoving(float a_decelerationMult)
		// (1.10.163.0 RVA 0x0DAEDA0 -> Address Library REL::ID(940952)).
		void StopActorMovingNative(RE::Actor* a_actor, float a_decelMult = 1.0f)
		{
			if (!a_actor) {
				return;
			}
			using func_t = void (*)(RE::Actor*, float);
			REL::Relocation<func_t> func{ REL::ID(940952) };
			func(a_actor, a_decelMult);
		}

		// Native Fallout 4 BuildABot::InitializeToIdleAnimation(Actor& a_actor, bool a_instant)
		// (1.10.163.0 RVA 0x09EAAF0 -> Address Library REL::ID(1179906)).
		// Executes ActionInstantInitializeToBaseState_DO (when a_instant == true) followed by
		// ActionTurnStop and ActionMoveStop, snapping any actor's animation graph cleanly into
		// a regular neutral standing pose (MT_Idle) while keeping head-tracking live.
		bool InitializeToIdleAnimationNative(RE::Actor* a_actor, bool a_instant = true)
		{
			if (!a_actor) {
				return false;
			}
			using func_t = bool (*)(RE::Actor&, bool);
			REL::Relocation<func_t> func{ REL::ID(1179906) };
			return func(*a_actor, a_instant);
		}

		// Native Fallout 4 ActorUtils::ChangeAnimFlavor(Actor& a_actor, const BGSKeyword* a_keyword)
		// (1.10.163.0 RVA 0x0CA5ED0 -> Address Library REL::ID(288731)).
		bool ChangeAnimFlavorNative(RE::Actor* a_actor, const RE::BGSKeyword* a_keyword)
		{
			if (!a_actor) {
				return false;
			}
			using func_t = bool (*)(RE::Actor&, const RE::BGSKeyword*);
			REL::Relocation<func_t> func{ REL::ID(288731) };
			return func(*a_actor, a_keyword);
		}

		RE::BGSKeyword* FindActiveAnimFlavorKeyword(const RE::Actor* a_actor)
		{
			if (!a_actor) {
				return nullptr;
			}
			const auto typed = RE::BGSKeyword::GetTypedKeywords();
			if (!typed) {
				return nullptr;
			}
			const auto& flavors = (*typed)[RE::stl::to_underlying(RE::KeywordType::kAnimFlavor)];
			for (RE::BGSKeyword* kw : flavors) {
				if (kw && a_actor->HasKeyword(kw, nullptr)) {
					return kw;
				}
			}
			return nullptr;
		}

		// Native Fallout 4 Actor::SetRestrained(bool a_restrained) (0x0D8A0D0 -> REL::ID(316742))
		// + AI movement cancel (0x0DAEEC0 -> REL::ID(927158)) + kMovementBlocked + Speed=0 +
		// ActionInstantInitializeToBaseState. Unlike Actor::SetProcessMe(false) (`tai`), this
		// keeps the animation graph and LooksMenu head-tracking (`spLookTarget`) 100% live in a
		// regular standing pose while preventing walk-cycle shuffling!
		void SetActorRestrainedNative(RE::Actor* a_actor, bool a_restrained)
		{
			if (!a_actor) {
				return;
			}
			using set_restrained_t = std::uint32_t (*)(RE::Actor*, bool);
			REL::Relocation<set_restrained_t> setRestrained{ REL::ID(316742) };
			if (a_restrained) {
				a_actor->boolFlags.set(RE::Actor::BOOL_FLAGS::kMovementBlocked);
				setRestrained(a_actor, true);
				using cancel_move_t = void (*)(RE::Actor*);
				REL::Relocation<cancel_move_t> cancelMove{ REL::ID(927158) };
				cancelMove(a_actor);
				StopActorMovingNative(a_actor, 1.0f);
				a_actor->SetGraphVariableFloat("Speed", 0.0f);
				a_actor->SetGraphVariableFloat("SpeedSampled", 0.0f);
				a_actor->NotifyAnimationGraphImpl("IdleStopInstant");
				InitializeToIdleAnimationNative(a_actor, true);
			} else {
				a_actor->boolFlags.reset(RE::Actor::BOOL_FLAGS::kMovementBlocked);
				setRestrained(a_actor, false);
			}
		}

		// Snaps an actor onto a_pos/a_yaw, stops locomotion, zeroes walk-cycle Speed, and
		// invokes ActionInstantInitializeToBaseState so they hold a clean regular stand (MT_Idle).
		void PlantActorInRegularStand(RE::Actor* a_actor, const RE::NiPoint3& a_pos, float a_yaw)
		{
			if (!a_actor) {
				return;
			}
			a_actor->SetPosition(a_pos, true);
			a_actor->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, a_yaw });
			StopActorMovingNative(a_actor, 1.0f);
			a_actor->SetGraphVariableFloat("Speed", 0.0f);
			a_actor->SetGraphVariableFloat("SpeedSampled", 0.0f);
			a_actor->NotifyAnimationGraphImpl("IdleStopInstant");
			InitializeToIdleAnimationNative(a_actor, true);
		}

		void ResetThirdPersonCameraState(RE::ThirdPersonState* a_tp)
		{
			if (!a_tp) {
				return;
			}
			a_tp->animatorMode = false;
			a_tp->freeRotationEnabled = false;
			a_tp->SetFreeRotationMode(false, true);
			a_tp->freeRotation = RE::NiPoint2{ 0.0f, 0.0f };
			a_tp->targetZoomOffset = 0.0f;
			a_tp->currentZoomOffset = 0.0f;
		}

		// Native Fallout 4 LooksMenuUtils::ShowLooksMenu(target, mode, femaleSpouse, maleSpouse, vendor)
		// (1.10.163.0 RVA 0x0B42C40 -> Address Library REL::ID(411372)).
		// mode == 1 opens full character customization without the MQ101 Change Sex button.
		void ShowLooksMenuNative(RE::TESObjectREFR* a_target, std::uint32_t a_mode = 1u)
		{
			if (!a_target) {
				return;
			}
			using func_t = void (*)(RE::TESObjectREFR*, std::uint32_t, RE::TESObjectREFR*, RE::TESObjectREFR*, RE::TESObjectREFR*);
			REL::Relocation<func_t> func{ REL::ID(411372) };
			func(a_target, a_mode, nullptr, nullptr, nullptr);
		}

		// Verified layout of Fallout 4 FreeCameraState (inherits RE::TESCameraState, sizeof == 0x28).
		// In FreeCameraState::GetRotation (0x141245560) & UpdateMovement (0x141245bb0):
		//   NiMatrix3::FromEulerAnglesZXY(&mat, yaw /*+0x38*/, pitch /*+0x34*/, 0.0f)
		struct FreeCameraStateLayout : public RE::TESCameraState
		{
			RE::NiPoint3 translation;     // 0x28
			float pitch;                  // 0x34 (Rotation.x -> aroundX(-pitch))
			float yaw;                    // 0x38 (Rotation.y -> aroundZ(-yaw))
			RE::NiPoint2 upDown;          // 0x3C
			RE::NiPoint2 leftThumbstick;  // 0x44
			RE::NiPoint2 rightThumbstick; // 0x4C
			std::int16_t worldZDirection; // 0x54
			bool runInput;                // 0x56
			bool lockToZPlane;            // 0x57
		};
		static_assert(offsetof(FreeCameraStateLayout, translation) == 0x28);
		static_assert(offsetof(FreeCameraStateLayout, pitch) == 0x34);
		static_assert(offsetof(FreeCameraStateLayout, yaw) == 0x38);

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
			float a_playerYaw,
			float a_desiredDist = 65.0f,
			float a_yawSwingOffset = 0.0f,
			float a_heightAdjust = 0.0f)
		{
			if (!a_cam || !a_tp) {
				return;
			}
			const float desiredFrontYaw = Wrap2Pi(a_playerYaw + kPi + a_yawSwingOffset);

			float minDist = 0.0f;
			float maxDist = 150.0f;
			if (auto* s = FindIniSetting("fVanityModeMinDist:Camera"sv)) {
				minDist = s->GetFloat();
			}
			if (auto* s = FindIniSetting("fVanityModeMaxDist:Camera"sv)) {
				maxDist = s->GetFloat();
			}
			float portraitZoom = (maxDist > minDist + 1.0f)
				? ((a_desiredDist - minDist) / (maxDist - minDist))
				: 0.43f;
			portraitZoom = std::clamp(portraitZoom, 0.12f, 0.95f);

			a_tp->zoomingInto1st = false;
			a_tp->show3rdPersonModel = true;
			a_tp->applyOffsets = true;
			a_tp->freeRotationEnabled = true;
			a_tp->animatorMode = true;
			a_tp->targetZoomOffset = portraitZoom;
			a_tp->currentZoomOffset = portraitZoom;
			a_tp->cameraHeightAdjust = a_heightAdjust;
			a_tp->targetShoulderOffset.x = 0.0f;
			a_tp->currentShoulderOffset.x = 0.0f;

			// Attempt 1: world-yaw convention (UseScreenSpaceMovement() == true in FO4)
			a_tp->freeRotation = RE::NiPoint2{ desiredFrontYaw, 0.0f };
			a_tp->UpdateRotation();

			// Verify result; if UpdateRotation() added playerYaw on top (UseScreenSpaceMovement() == false),
			// switch to relative offset (pi + swing) so currentYaw lands squarely on desiredFrontYaw.
			if (std::fabs(ShortestAngleDiff(a_tp->currentYaw, desiredFrontYaw)) > 0.25f) {
				a_tp->freeRotation = RE::NiPoint2{ Wrap2Pi(kPi + a_yawSwingOffset), 0.0f };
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
				bool changed = (writeIdx != origCount);
				for (std::int8_t i = 0; i < writeIdx; ++i) {
					if (auto* hp = a_npc->headParts[i]) {
						if (!afterList.empty()) afterList += ", ";
						afterList += fmt::format("{}(t={})",
							hp->formEditorID.c_str() ? hp->formEditorID.c_str() : "?",
							static_cast<int>(hp->type.underlying()));
					}
				}
				if (changed || beforeList.find(",ex=1)") != std::string::npos || beforeList != afterList) {
					F4SE::log::info(
						"Aligned headParts for 0x{:08X} -> {}: [{}] => [{}]",
						a_npc->GetFormID(),
						a_race->formEditorID.c_str() ? a_race->formEditorID.c_str() : "?",
						beforeList, afterList);
				}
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
		if (!_sinkInstalled) {
			if (auto* ui = RE::UI::GetSingleton()) {
				ui->RegisterSink<RE::MenuOpenCloseEvent>(static_cast<RE::BSTEventSink<RE::MenuOpenCloseEvent>*>(this));
				_sinkInstalled = true;
				F4SE::log::info("Installed AnthroCore MenuOpenCloseEvent sink for MQ101 species picker");
			}
		}
		if (!_looksEventSinkInstalled) {
			if (auto* lme = LooksMenuEventHelper::GetSingleton()) {
				lme->RegisterSink(static_cast<RE::BSTEventSink<LooksMenuEvent>*>(this));
				_looksEventSinkInstalled = true;
				F4SE::log::info("Installed AnthroCore LooksMenuEvent sink for Body tab camera swing");
			}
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

	void RacePicker::ResetSessionState(bool a_isNewGame)
	{
		bool releaseLock = false;
		bool unhidePlayer = false;
		std::uint32_t pausedSpouseID = 0;
		RE::BGSKeyword* savedFlavor = nullptr;
		{
			std::scoped_lock lk(_mutex);
			releaseLock = _transitionInputLocked;
			unhidePlayer = _playerHiddenForSpouse;
			pausedSpouseID = _spouseAiPaused ? _spouseActorFormID : 0u;
			savedFlavor = _savedSpouseAnimFlavor;
			_transitionInputLocked = false;
			_bodyEditActive = false;
			_bodyCamBlend = 0.0f;
			_stage = Stage::kIdle;
			_headsUpShownThisSession = false;
			_userSkippedMQ101 = false;
			_isFreshNewGame = a_isNewGame;
			_altStartHeadsUpShown = false;
			_altStartSkipped = false;
			_altStartWaitExitSanctuary = false;
			_altStartSawTerminal = false;
			_standaloneMode = false;
			_reopenLooksMenuAfterSwap = false;
			_reopenedLooksMenuOpened = false;
			_needsPostOpenCameraSnap = false;
			_spouseLooksMenuOpened = false;
			_spouseAiPaused = false;
			_playerHiddenForSpouse = false;
			_wasThirdPersonBeforeSpouse = false;
			_hasMirrorCloseAnchor = false;
			_hasPlayerLooksMenuSpot = false;
			_hasPlayerLooksMenuCamPos = false;
			_delayTimer = 0.0f;
			_mirrorExitElapsed = 0.0f;
			_mirrorPostClearTimer = 0.0f;
			_watchdogPollTimer = 0.0f;
			_watchdogCooldown = 0.0f;
			_watchdogRetries = 0;
			_mirrorClosePos = {};
			_mirrorCloseYaw = 0.0f;
			_playerLooksMenuPos = {};
			_playerLooksMenuYaw = 0.0f;
			_playerLooksMenuCamPos = {};
			_spouseActorFormID = 0;
			_savedSpousePos = {};
			_savedSpouseYaw = 0.0f;
			_savedPlayerPosForSpouse = {};
			_savedPlayerYawForSpouse = 0.0f;
			_spouseBaseSpot = {};
			_spouseBaseYaw = 0.0f;
			_spouseBaseCamPos = {};
			_spouseCamPos = {};
			_spouseCamYaw = 0.0f;
			_savedSpouseAnimFlavor = nullptr;
			_selectedPlayerRace = nullptr;
			_selectedSpouseRace = nullptr;
			_persistedPlayerRaceFormID = 0;
			_persistedSpouseRaceFormID = 0;
			_pendingMainThreadAction = nullptr;
		}
		if (pausedSpouseID != 0) {
			if (auto* spouse = RE::TESForm::GetFormByID<RE::Actor>(pausedSpouseID)) {
				if (savedFlavor) {
					ChangeAnimFlavorNative(spouse, savedFlavor);
				}
				SetActorRestrainedNative(spouse, false);
			}
		}
		if (unhidePlayer) {
			if (auto* player = RE::PlayerCharacter::GetSingleton()) {
				if (auto* p3d = player->Get3D(false)) {
					p3d->SetAppCulled(false);
				}
			}
		}
		if (auto* cam = RE::PlayerCamera::GetSingleton();
			cam && cam->currentState && cam->currentState->id == RE::CameraStates::kFree) {
			if (auto fp = cam->GetState(RE::CameraStates::kFirstPerson)) {
				cam->SetState(fp.get());
			}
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
		std::uint32_t prevPlayer = 0;
		{
			std::scoped_lock lk(_mutex);
			prevPlayer = _persistedPlayerRaceFormID;
			_persistedPlayerRaceFormID = 0;
			_persistedSpouseRaceFormID = 0;
			_watchdogPollTimer = 0.0f;
			_watchdogCooldown = 0.0f;
			_watchdogRetries = 0;
		}
		if (prevPlayer != 0) {
			F4SE::log::info("Cosave revert received (cleared persisted species guard 0x{:08X})", prevPlayer);
		}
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
		// Must be actively in MQ101's pre-war bathroom mirror window (stage 1..34).
		// Rejects stage 0 (unstarted/bypassed by alternate-start mods like SKK Synthetic Player / Start Me Up).
		if (!mq101 || mq101->currentStage == 0u || mq101->currentStage >= kMQ101PostMirrorStageCutoff) {
			return false;
		}
		// Once MQ101PlayerScript::OnGetUp completes the bathroom mirror, it sets Tutorial stage 2025.
		// Checking this prevents re-triggering if the player saves/reloads in pre-war Sanctuary and runs slm.
		if (const auto* tut = RE::TESForm::GetFormByID<RE::TESQuest>(kTutorialQuestFormID)) {
			if (tut->currentStage >= kTutorialMirrorDoneStage) {
				return false;
			}
		}
		// Confirm the player is physically in Pre-War SanctuaryHillsWorld (0x000A7FF4),
		// never an alternate-start chargen interior/cell.
		constexpr std::uint32_t kSanctuaryHillsWorldFormID = 0x000A7FF4u;
		const auto* player = RE::PlayerCharacter::GetSingleton();
		const auto* cell = player ? player->GetParentCell() : nullptr;
		if (!cell || cell->IsInterior() || !cell->worldSpace ||
			cell->worldSpace->formID != kSanctuaryHillsWorldFormID) {
			return false;
		}
		// Confirm a live MQ101 spouse is actually present in the bathroom (hybrid alt-starts
		// like SKK Synthetic Player reuse SanctuaryHillsWorld without a spouse and run their own
		// terminal sequence, so they must take the Alternate-Start path instead).
		const auto* spouseM = FindLiveMQ101Spouse(true);
		const auto* spouseF = FindLiveMQ101Spouse(false);
		const bool hasLiveSpouse =
			(spouseM && spouseM->Get3D() != nullptr) ||
			(spouseF && spouseF->Get3D() != nullptr);
		if (!hasLiveSpouse) {
			return false;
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

		// Track optional post-player Spouse LooksMenu open/close cleanly.
		// NOTE: PlayerCharacter::Update pauses while CameraStates::kFree (FreeCameraState) is active,
		// so we dispatch post-open and post-close actions via F4SE::GetTaskInterface()->AddTask()
		// which runs on the main loop unconditionally even in free-camera mode!
		bool queueSpouseEnforce = false;
		bool queueSpouseRestore = false;
		{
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

			if (_stage == Stage::kWaitForSpouseLooksMenuClose) {
				if (a_event.opening) {
					_spouseLooksMenuOpened = true;
					queueSpouseEnforce = true;
				} else if (_spouseLooksMenuOpened) {
					_spouseLooksMenuOpened = false;
					_stage = Stage::kDoneForMQ101;
					queueSpouseRestore = true;
				}
			}
		}

		if (queueSpouseEnforce) {
			if (const auto* tasks = F4SE::GetTaskInterface()) {
				tasks->AddTask([this]() { EnforceSpouseLooksMenuView(); });
			}
			return RE::BSEventNotifyControl::kContinue;
		}
		if (queueSpouseRestore) {
			if (const auto* tasks = F4SE::GetTaskInterface()) {
				tasks->AddTask([this]() { RestoreAfterSpouseLooksMenu(); });
			}
			return RE::BSEventNotifyControl::kContinue;
		}

		std::scoped_lock lk(_mutex);

		const auto& reg = RaceRegistry::GetSingleton();
		if (!reg.GetConfig().enableMirrorSpeciesPicker || reg.GetRaceCount() == 0 || _pickerDisabledForLaunch) {
			return RE::BSEventNotifyControl::kContinue;
		}

		if (a_event.opening) {
			if (_stage == Stage::kIdle) {
				if (!_headsUpShownThisSession && IsInMQ101MirrorWindow()) {
					// Mirror #1 opening in MQ101 -> show blocking modal heads-up right over the mirror
					_headsUpShownThisSession = true;
					_pendingMainThreadAction = [this]() { ShowMQ101MirrorHeadsUp(); };
				} else if (_isFreshNewGame && !_altStartHeadsUpShown && !_altStartSkipped &&
						   _persistedPlayerRaceFormID == 0u && !IsInMQ101MirrorWindow()) {
					// Alternate-start / non-mirror LooksMenu opening on a fresh New Game ->
					// inform the user immediately and wait for the alt-start mod to finish before prompting.
					_altStartHeadsUpShown = true;
					_pendingMainThreadAction = [this]() { ShowAltStartHeadsUp(); };
				}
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
				_altStartSawTerminal = false;
			} else if (_altStartHeadsUpShown && !_altStartSkipped && _stage == Stage::kIdle) {
				// Alternate-start LooksMenu just closed -> wait until the alt-start mod finishes
				// its own setup menus/teleports/fades and hands control to the player.
				_stage = Stage::kWaitForAltStartSettle;
				_delayTimer = 2.0f;
			}
		}
		return RE::BSEventNotifyControl::kContinue;
	}

	RE::BSEventNotifyControl RacePicker::ProcessEvent(
		const LooksMenuEvent& a_event,
		RE::BSTEventSource<LooksMenuEvent>*)
	{
		const bool isStart = (a_event.type == LooksMenuEvent::EventType::kStartBodyEdit);
		const bool isEnd = (a_event.type == LooksMenuEvent::EventType::kEndBodyEdit);
		if (!isStart && !isEnd) {
			return RE::BSEventNotifyControl::kContinue;
		}

		bool forSpouse = false;
		bool activeManaged = false;
		{
			std::scoped_lock lk(_mutex);
			if (_stage == Stage::kWaitForReopenedLooksMenuClose && _reopenedLooksMenuOpened) {
				_bodyEditActive = isStart;
				activeManaged = true;
			} else if (_stage == Stage::kWaitForSpouseLooksMenuClose && _spouseLooksMenuOpened) {
				_bodyEditActive = isStart;
				activeManaged = true;
				forSpouse = true;
			}
		}

		if (activeManaged) {
			F4SE::log::info(
				"LooksMenu Body tab {} ({}) -> swinging camera to {}",
				isStart ? "entered" : "exited",
				forSpouse ? "spouse" : "player",
				isStart ? "full-body 3/4 view" : "portrait framing");
			if (forSpouse) {
				if (const auto* tasks = F4SE::GetTaskInterface()) {
					tasks->AddTask([this, isStart]() { ApplySpouseBodyEditView(isStart); });
				}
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
				// In vanilla Fallout 4 (and Start Me Up), the bathroom mirror exit animation +
				// OnGetUp(FaceGenSink) [Utility.Wait(0.25) -> SetInCharGen(false) -> RequestAutoSave() ->
				// Utility.Wait(0.25) -> MQ101EnableLayer.EnablePlayerControls() -> Tutorial.SetStage(2025)]
				// typically takes ~3.6-4.5s (longer under heavy script load or slow autosave).
				// Waiting for Tutorial >= 2025 guarantees MQ101EnableLayer is unlocked before our
				// modal picker pauses game time; only treat as an alternate-start hijack if
				// TerminalMenu opens, the player leaves Pre-War Sanctuary, or 8.0s of unpaused
				// gameplay pass without Tutorial reaching 2025.
				auto* ui = RE::UI::GetSingleton();
				auto* player = RE::PlayerCharacter::GetSingleton();
				const bool pausedMenu = !ui ||
					ui->GetMenuOpen("PauseMenu") ||
					ui->GetMenuOpen("LoadingMenu") ||
					ui->GetMenuOpen("MessageBoxMenu") ||
					ui->GetMenuOpen("Console");
				if (!pausedMenu) {
					_mirrorExitElapsed += a_delta;
				}
				const bool inFurniture = (player && player->currentProcess)
					? static_cast<bool>(player->currentProcess->GetOccupiedFurniture())
					: false;
				const bool inCharGen = player ? (player->byCharGenFlag != 0) : false;
				const auto* tut = RE::TESForm::GetFormByID<RE::TESQuest>(kTutorialQuestFormID);
				const std::uint16_t tutStage = tut ? tut->currentStage : 0u;
				const bool tutorialMirrorDone = tutStage >= kTutorialMirrorDoneStage;
				const bool terminalOpened = ui && ui->GetMenuOpen("TerminalMenu");
				if (terminalOpened) {
					_altStartSawTerminal = true;
				}
				constexpr std::uint32_t kSanctuaryHillsWorldFormID = 0x000A7FF4u;
				const auto* cell = player ? player->GetParentCell() : nullptr;
				const bool inPrewarSanctuary =
					cell && !cell->IsInterior() && cell->worldSpace &&
					cell->worldSpace->formID == kSanctuaryHillsWorldFormID;

				if (tutorialMirrorDone && !terminalOpened) {
					_mirrorPostClearTimer += a_delta;
					if (_mirrorPostClearTimer >= 0.05f) {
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
				} else {
					_mirrorPostClearTimer = 0.0f;
					constexpr float kAltStartHijackTimeoutSec = 8.0f;
					const bool leftSanctuary = (cell != nullptr) && !inPrewarSanctuary;
					if (terminalOpened || leftSanctuary || _mirrorExitElapsed >= kAltStartHijackTimeoutSec) {
						const float elapsed = _mirrorExitElapsed;
						_stage = Stage::kWaitForAltStartSettle;
						_standaloneMode = true;
						_altStartWaitExitSanctuary = inPrewarSanctuary;
						_delayTimer = 2.0f;
						action = [elapsed, tutStage, terminalOpened, inPrewarSanctuary]() {
							F4SE::log::info(
								"MQ101 mirror hijacked by alternate-start mod (elapsed={:.2f}s, tutStage={}, termOpen={}, inPrewarSanctuary={}); waiting for setup to finish",
								elapsed, tutStage, terminalOpened, inPrewarSanctuary);
						};
					}
				}
			} else if (_stage == Stage::kWaitForAltStartSettle) {
				// Wait until the alternate-start mod finishes all setup menus, terminals, furniture
				// animations (e.g. typing on SKK Synthetic Player's setup terminal), fades, teleports,
				// and chargen locks, leaving the player standing freely in live gameplay for 2.0s straight.
				auto* ui = RE::UI::GetSingleton();
				auto* player = RE::PlayerCharacter::GetSingleton();
				if (ui && ui->GetMenuOpen("TerminalMenu")) {
					_altStartSawTerminal = true;
				}
				const bool busyMenu = !ui || ui->menuMode ||
					ui->GetMenuOpen("LooksMenu") ||
					ui->GetMenuOpen("MessageBoxMenu") ||
					ui->GetMenuOpen("LoadingMenu") ||
					ui->GetMenuOpen("FaderMenu") ||
					ui->GetMenuOpen("TerminalMenu") ||
					ui->GetMenuOpen("DialogueMenu") ||
					ui->GetMenuOpen("PauseMenu");
				const bool inFurniture = (player && player->currentProcess)
					? static_cast<bool>(player->currentProcess->GetOccupiedFurniture())
					: false;
				constexpr std::uint32_t kSanctuaryHillsWorldFormID = 0x000A7FF4u;
				const auto* cell = player ? player->GetParentCell() : nullptr;
				const bool inPrewarSanctuary =
					cell && !cell->IsInterior() && cell->worldSpace &&
					cell->worldSpace->formID == kSanctuaryHillsWorldFormID;

				// Recovery guard: if extreme script lag caused vanilla MQ101 OnGetUp to finish
				// after kAltStartHijackTimeoutSec while still in the bathroom (and no TerminalMenu
				// was ever opened), resume the normal MQ101 species picker cleanly.
				if (_altStartWaitExitSanctuary && !_altStartSawTerminal && inPrewarSanctuary && !busyMenu) {
					const auto* tut = RE::TESForm::GetFormByID<RE::TESQuest>(kTutorialQuestFormID);
					const auto* mq101 = RE::TESForm::GetFormByID<RE::TESQuest>(kMQ101QuestFormID);
					if (tut && tut->currentStage >= kTutorialMirrorDoneStage &&
						mq101 && mq101->currentStage < kMQ101PostMirrorStageCutoff) {
						const std::uint16_t tutStage = tut->currentStage;
						_stage = Stage::kPickPlayerSpecies;
						_standaloneMode = false;
						_altStartWaitExitSanctuary = false;
						_reopenLooksMenuAfterSwap = true;
						action = [this, tutStage]() {
							F4SE::log::info(
								"MQ101 mirror teardown completed late (tutStage={}); recovering normal species picker",
								tutStage);
							ShowSpeciesPage(false, 0);
						};
					}
				}

				if (!action) {
					const bool stillInPrewarSanctuary = _altStartWaitExitSanctuary && inPrewarSanctuary;
					const bool playerReady = player && player->Get3D() != nullptr && player->byCharGenFlag == 0 &&
						!inFurniture && !stillInPrewarSanctuary;
					if (busyMenu || !playerReady) {
						_delayTimer = 2.0f;
					} else {
						_delayTimer -= a_delta;
						if (_delayTimer <= 0.0f) {
							_stage = Stage::kIdle;
							_isFreshNewGame = false;
							_altStartWaitExitSanctuary = false;
							action = [this]() {
								F4SE::log::info("Alternate-start setup settled in live gameplay; offering AnthroCore species picker");
								ShowAltStartPickerPrompt();
							};
						}
					}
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
					const bool offerSpouse = !_standaloneMode;
					_stage = offerSpouse ? Stage::kOfferSpouseCustomize : Stage::kIdle;
					action = [this, offerSpouse]() {
						RestorePlayerControlsAndCamera();
						if (offerSpouse) {
							ShowSpouseCustomizePrompt();
						}
					};
				}
			}
		}

		if (action) {
			action();
		}

		// Smoothly swing & zoom camera between 65u head portrait and 112u full-body 3/4 view
		// when entering/exiting the Body tab inside our reopened Player LooksMenu.
		bool updatePlayerBodySwing = false;
		{
			std::scoped_lock lk(_mutex);
			updatePlayerBodySwing = (_stage == Stage::kWaitForReopenedLooksMenuClose && _reopenedLooksMenuOpened);
		}
		if (updatePlayerBodySwing) {
			UpdatePlayerBodyCameraSwing(a_delta);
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

	void RacePicker::ShowAltStartHeadsUp()
	{
		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!mgr) {
			return;
		}

		constexpr auto kHeader = "AnthroCore - Alternate Start Detected";
		constexpr auto kBody =
			"AnthroCore detected an alternate-start character creator (e.g. SKK Synthetic Player or Start Me Up).\n\n"
			"1. Select your Male or Female sex and finish any setup terminal/teleport first (ignore human face sculpting for now).\n"
			"2. Once you are standing freely in the world (off any terminal), AnthroCore will prompt you to choose your species and reopen customization.";

		auto* cb = new LambdaMessageCallback([this](std::uint8_t a_btn) {
			std::scoped_lock lk(_mutex);
			if (a_btn == 1) {
				_altStartSkipped = true;
				_isFreshNewGame = false;
				_stage = Stage::kIdle;
				F4SE::log::info("User chose Stay Human (Skip) at alternate-start LooksMenu heads-up");
			}
		});

		mgr->Create(
			kHeader,
			kBody,
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			"Got It",
			"Stay Human (Skip)",
			nullptr,
			nullptr,
			true);
	}

	void RacePicker::ShowAltStartPickerPrompt()
	{
		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!mgr) {
			return;
		}

		constexpr auto kHeader = "AnthroCore - Choose Your Species";
		constexpr auto kBody =
			"Are you finished with alternate-start setup (including any setup terminal) and ready to choose your AnthroCore species?";

		auto* cb = new LambdaMessageCallback([this](std::uint8_t a_btn) {
			if (a_btn == 0) {
				OpenStandalonePlayerPicker();
			} else if (a_btn == 1) {
				std::scoped_lock lk(_mutex);
				_stage = Stage::kWaitForAltStartSettle;
				_delayTimer = 5.0f;
				F4SE::log::info("User deferred alternate-start species prompt until setup/terminal completes");
			} else {
				std::scoped_lock lk(_mutex);
				_altStartSkipped = true;
				F4SE::log::info("User chose Stay Human (Skip) at post-alternate-start species prompt");
			}
		});

		mgr->Create(
			kHeader,
			kBody,
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			"Choose Species Now",
			"Wait (Still Doing Setup)",
			"Stay Human (Skip)",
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

		// Build flat option list: index 0 = Human, 1..N = discovered playable custom races.
		// When multiple mods define a race with the same display name (e.g. "Cheetah" in both
		// FFO and Felines), append the source plugin stem so the player can tell them apart:
		//   "Cheetah (FFO)" vs "Cheetah (Felines)"
		auto toLower = [](std::string_view s) {
			std::string out;
			out.reserve(s.size());
			for (unsigned char c : s) {
				out.push_back(static_cast<char>(std::tolower(c)));
			}
			return out;
		};
		auto stripPluginExt = [&](std::string_view plugin) -> std::string {
			if (plugin.size() > 4) {
				const std::string ext = toLower(plugin.substr(plugin.size() - 4));
				if (ext == ".esp" || ext == ".esm" || ext == ".esl") {
					return std::string(plugin.substr(0, plugin.size() - 4));
				}
			}
			return std::string(plugin);
		};

		std::unordered_map<std::string, std::size_t> nameCounts;
		std::unordered_map<std::string, std::size_t> namePluginCounts;
		nameCounts.reserve(races.size());
		namePluginCounts.reserve(races.size());
		for (const auto& dr : races) {
			const char* nm = dr->race->GetFullName();
			const std::string base = (nm && nm[0]) ? std::string(nm) : dr->edid;
			const std::string lowBase = toLower(base);
			++nameCounts[lowBase];
			const std::string stem = stripPluginExt(dr->pluginName);
			++namePluginCounts[lowBase + "|" + toLower(stem)];
		}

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
			std::string base = (nm && nm[0]) ? std::string(nm) : dr->edid;
			const std::string lowBase = toLower(base);
			std::string label;
			if (nameCounts[lowBase] > 1u) {
				const std::string stem = stripPluginExt(dr->pluginName);
				if (!stem.empty()) {
					if (namePluginCounts[lowBase + "|" + toLower(stem)] > 1u) {
						label = fmt::format("{} ({} - {})", base, stem, dr->edid);
					} else {
						label = fmt::format("{} ({})", base, stem);
					}
				} else {
					label = fmt::format("{} ({})", base, dr->edid);
				}
			} else {
				label = std::move(base);
			}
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
		bool shouldRestoreFreeCam = false;
		float restoreTrans = 10.0f;
		float restoreRot = 3.0f;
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
			if (_hasSavedFreeCamSpeeds) {
				restoreTrans = _savedFreeCamTransSpeed;
				restoreRot = _savedFreeCamRotSpeed;
				_hasSavedFreeCamSpeeds = false;
				shouldRestoreFreeCam = true;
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
		if (shouldRestoreFreeCam) {
			if (auto* s = FindIniSetting("fFreeCameraTranslationSpeed:Camera"sv)) {
				s->SetFloat(restoreTrans);
			}
			if (auto* s = FindIniSetting("fFreeCameraRotationSpeed:Camera"sv)) {
				s->SetFloat(restoreRot);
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
			{
				std::scoped_lock lk(_mutex);
				_playerLooksMenuPos = newPos;
				_playerLooksMenuYaw = anchorYaw;
				_hasPlayerLooksMenuSpot = true;
				_hasPlayerLooksMenuCamPos = false;
			}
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
			_bodyEditActive = false;
			_bodyCamBlend = 0.0f;
		}
		// Lazy-register LooksMenuEvent sink in case LooksMenuEventHelper initialized after kGameDataReady
		if (!_looksEventSinkInstalled) {
			if (auto* lme = LooksMenuEventHelper::GetSingleton()) {
				lme->RegisterSink(static_cast<RE::BSTEventSink<LooksMenuEvent>*>(this));
				_looksEventSinkInstalled = true;
				F4SE::log::info("Installed AnthroCore LooksMenuEvent sink for Body tab camera swing (lazy)");
			}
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
		RE::NiPoint3 camWorld{};
		if (cam->cameraRoot) {
			camWorld = cam->cameraRoot->world.translate;
			std::scoped_lock lk(_mutex);
			_playerLooksMenuCamPos = camWorld;
			_hasPlayerLooksMenuCamPos = true;
		}
		F4SE::log::info(
			"Post-LooksMenu-open camera check (stateId={}, playerYaw={:.2f}, curYaw={:.2f}, heading={:.2f}, camWorld=({:.1f},{:.1f},{:.1f}), tgtSh=({:.1f},{:.1f},{:.1f}), curSh=({:.1f},{:.1f},{:.1f}), rootOff=({:.1f},{:.1f},{:.1f}))",
			curStateId, playerYaw, tp->currentYaw, cam->heading,
			camWorld.x, camWorld.y, camWorld.z,
			tp->targetShoulderOffset.x, tp->targetShoulderOffset.y, tp->targetShoulderOffset.z,
			tp->currentShoulderOffset.x, tp->currentShoulderOffset.y, tp->currentShoulderOffset.z,
			tp->rootOffset.x, tp->rootOffset.y, tp->rootOffset.z);
	}

	void RacePicker::UpdatePlayerBodyCameraSwing(float a_delta)
	{
		if (a_delta <= 0.0f || a_delta > 0.25f) {
			return;
		}

		float target = 0.0f;
		float prevBlend = 0.0f;
		float curBlend = 0.0f;
		bool slideInBathroom = false;
		RE::NiPoint3 baseSpot{};
		float baseYaw = 0.0f;
		{
			std::scoped_lock lk(_mutex);
			target = _bodyEditActive ? 1.0f : 0.0f;
			prevBlend = _bodyCamBlend;
			if (std::fabs(prevBlend - target) < 1e-4f) {
				return;
			}
			const float rate = _bodyEditActive ? 2.4f : 2.8f; // ~0.40s smooth glide
			if (prevBlend < target) {
				_bodyCamBlend = std::min(target, prevBlend + a_delta * rate);
			} else {
				_bodyCamBlend = std::max(target, prevBlend - a_delta * rate);
			}
			curBlend = _bodyCamBlend;
			slideInBathroom = !_standaloneMode && _hasPlayerLooksMenuSpot;
			baseSpot = _playerLooksMenuPos;
			baseYaw = _playerLooksMenuYaw;
		}

		// Smoothstep easing for cinematic camera swing
		const float s = curBlend * curBlend * (3.0f - 2.0f * curBlend);

		auto* player = RE::PlayerCharacter::GetSingleton();
		auto* cam = RE::PlayerCamera::GetSingleton();
		if (!player || !cam) {
			return;
		}

		// In Sanctuary's compact bathroom, slide player up to 38u back toward the open hallway
		// doorway while on Body tab so the mirror wall doesn't clamp camera zoom at 65u.
		if (slideInBathroom) {
			const float backX = -std::sin(baseYaw);
			const float backY = -std::cos(baseYaw);
			constexpr float kBodyStepBack = 38.0f;
			const RE::NiPoint3 pPos{
				baseSpot.x + backX * (kBodyStepBack * s),
				baseSpot.y + backY * (kBodyStepBack * s),
				baseSpot.z
			};
			player->SetPosition(pPos, true);
		}

		if (auto tp = cam->GetState<RE::ThirdPersonState>()) {
			const float playerYaw = slideInBathroom ? baseYaw : player->data.angle.z;
			const float dist = 65.0f + (112.0f - 65.0f) * s;
			const float yawSwing = 0.28f * s;     // gentle ~16 deg 3/4 hero-angle swing
			const float heightDrop = -24.0f * s;  // drop camera aim from head to mid-chest (head-to-feet)
			SnapThirdPersonCameraToFacePlayer(cam, tp.get(), playerYaw, dist, yawSwing, heightDrop);
		}
	}

	void RacePicker::RestorePlayerControlsAndCamera()
	{
		bool restoreSpot = false;
		RE::NiPoint3 baseSpot{};
		{
			std::scoped_lock lk(_mutex);
			_transitionInputLocked = false;
			restoreSpot = (!_standaloneMode && _hasPlayerLooksMenuSpot && _bodyCamBlend > 0.01f);
			baseSpot = _playerLooksMenuPos;
			_bodyEditActive = false;
			_bodyCamBlend = 0.0f;
		}
		if (restoreSpot) {
			if (auto* player = RE::PlayerCharacter::GetSingleton()) {
				player->SetPosition(baseSpot, true);
			}
		}
		RestoreShoulderOffsetAfterLooksMenu();
		// Release animator/free-rotation mode on 3rd-person camera so normal movement/look/POV resumes cleanly
		if (auto* cam = RE::PlayerCamera::GetSingleton()) {
			if (auto tp = cam->GetState<RE::ThirdPersonState>()) {
				ResetThirdPersonCameraState(tp.get());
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

	void RacePicker::ShowSpouseCustomizePrompt()
	{
		auto* player = RE::PlayerCharacter::GetSingleton();
		auto* mgr = RE::MessageMenuManager::GetSingleton();
		if (!player || !mgr) {
			std::scoped_lock lk(_mutex);
			_stage = Stage::kDoneForMQ101;
			return;
		}

		const bool playerIsFemale = player->GetNPC() ? (player->GetNPC()->GetSex() == 1) : false;
		auto* spouse = FindLiveMQ101Spouse(playerIsFemale);
		if (!spouse) {
			F4SE::log::info("No live MQ101 spouse actor found after player LooksMenu; skipping spouse customization prompt");
			std::scoped_lock lk(_mutex);
			_stage = Stage::kDoneForMQ101;
			return;
		}

		const std::uint32_t spouseFormID = spouse->GetFormID();
		const char* spouseLabel = playerIsFemale ? "Nate (Spouse)" : "Nora (Spouse)";
		const std::string header = fmt::format("AnthroCore - Customize {}", spouseLabel);
		const std::string body = fmt::format(
			"Would you like to customize {}'s appearance now?\n\n"
			"AnthroCore will briefly place {} in front of you in the bathroom, open LooksMenu, "
			"and restore everything when you press Done.",
			spouseLabel, spouseLabel);
		const std::string btnYes = fmt::format("Customize {}", spouseLabel);

		auto* cb = new LambdaMessageCallback([this, spouseFormID](std::uint8_t a_btn) {
			std::scoped_lock lk(_mutex);
			if (a_btn == 0) {
				_spouseActorFormID = spouseFormID;
				_pendingMainThreadAction = [this]() { StageSpouseForLooksMenu(); };
			} else {
				_stage = Stage::kDoneForMQ101;
				F4SE::log::info("User chose Skip - Start Playing at post-player spouse customization prompt");
			}
		});

		mgr->Create(
			header.c_str(),
			body.c_str(),
			cb,
			RE::WARNING_TYPES::kInGameMessage,
			btnYes.c_str(),
			"Skip - Start Playing",
			nullptr,
			nullptr,
			true);
	}

	void RacePicker::StageSpouseForLooksMenu()
	{
		auto* player = RE::PlayerCharacter::GetSingleton();
		std::uint32_t spouseID = 0;
		bool hasLooksSpot = false;
		RE::NiPoint3 looksPos{};
		float looksYaw = 0.0f;
		bool hasCamPos = false;
		RE::NiPoint3 looksCamPos{};
		{
			std::scoped_lock lk(_mutex);
			spouseID = _spouseActorFormID;
			hasLooksSpot = _hasPlayerLooksMenuSpot;
			looksPos = _playerLooksMenuPos;
			looksYaw = _playerLooksMenuYaw;
			hasCamPos = _hasPlayerLooksMenuCamPos;
			looksCamPos = _playerLooksMenuCamPos;
		}

		auto* spouse = (spouseID != 0) ? RE::TESForm::GetFormByID<RE::Actor>(spouseID) : nullptr;
		if (!player || !spouse) {
			F4SE::log::warn("Unable to stage spouse 0x{:08X} for LooksMenu; finishing MQ101 sequence", spouseID);
			std::scoped_lock lk(_mutex);
			_stage = Stage::kDoneForMQ101;
			_spouseActorFormID = 0;
			return;
		}

		auto* cam = RE::PlayerCamera::GetSingleton();
		const bool wasThirdPerson = (cam && cam->currentState)
			? (cam->currentState->id == RE::CameraStates::k3rdPerson)
			: false;

		// Reuse the EXACT unobstructed bathroom subject spot & floating 3rd-person camera world
		// position proven in the player's own LooksMenu #2.
		// Using FreeCameraState (CameraStates::kFree) places the camera lens at that exact floating
		// coordinate with ZERO Havok capsule collision (unlike standing the Player actor near the sink).
		const RE::NiPoint3 spouseSpot = hasLooksSpot ? looksPos : player->data.location;
		const float baseYaw = hasLooksSpot ? looksYaw : player->data.angle.z;

		RE::NiPoint3 camSpot{};
		bool usedCamPos = false;
		if (hasCamPos) {
			const float dist = std::hypot(looksCamPos.x - spouseSpot.x, looksCamPos.y - spouseSpot.y);
			if (dist >= 25.0f && dist <= 160.0f) {
				camSpot = looksCamPos;
				usedCamPos = true;
			}
		}
		if (!usedCamPos) {
			constexpr float kFallbackDist = 62.0f;
			constexpr float kEyeHeightOffset = 112.0f;
			camSpot = RE::NiPoint3{
				spouseSpot.x + std::sin(baseYaw) * kFallbackDist,
				spouseSpot.y + std::cos(baseYaw) * kFallbackDist,
				spouseSpot.z + kEyeHeightOffset
			};
		}

		const float camYaw = Wrap2Pi(std::atan2(spouseSpot.x - camSpot.x, spouseSpot.y - camSpot.y));
		const float spouseYaw = Wrap2Pi(camYaw + kPi);
		const RE::NiPoint3 origSpousePos = spouse->data.location;

		{
			std::scoped_lock lk(_mutex);
			_savedPlayerPosForSpouse = player->data.location;
			_savedPlayerYawForSpouse = player->data.angle.z;
			_savedSpousePos = origSpousePos;
			_savedSpouseYaw = spouse->data.angle.z;
			_wasThirdPersonBeforeSpouse = wasThirdPerson;
			_spouseBaseSpot = spouseSpot;
			_spouseBaseYaw = spouseYaw;
			_spouseBaseCamPos = camSpot;
			_spouseCamPos = camSpot;
			_spouseCamYaw = camYaw;
			_bodyEditActive = false;
			_bodyCamBlend = 0.0f;
			_spouseAiPaused = true;
			_playerHiddenForSpouse = true;
			_transitionInputLocked = false;
			_spouseLooksMenuOpened = false;
			_stage = Stage::kWaitForSpouseLooksMenuClose;
		}

		// Park Player 90u behind Spouse (clear even when Spouse steps 38u back on Body tab,
		// and away from origSpousePos) and cull Player 3D so Player can never collide or photobomb.
		const RE::NiPoint3 playerParkSpot{
			spouseSpot.x - std::sin(spouseYaw) * 90.0f,
			spouseSpot.y - std::cos(spouseYaw) * 90.0f,
			spouseSpot.z
		};
		player->SetPosition(playerParkSpot, true);
		if (auto* p3d = player->Get3D(false)) {
			p3d->SetAppCulled(true);
		}

		// Detach from any MQ101 furniture/AnimFlavor, stop movement, teleport cleanly onto
		// spouseSpot, and restrain movement while snapping straight into a regular neutral stand
		// with live animation graph & LooksMenu mouse-drag head tracking.
		if (spouse->currentProcess && spouse->currentProcess->GetOccupiedFurniture()) {
			spouse->InitiateGetUpPackage();  // Actor vtable slot 0x0F9 (ExitFurniture)
		}
		if (auto* activeFlavor = FindActiveAnimFlavorKeyword(spouse)) {
			{
				std::scoped_lock lk(_mutex);
				_savedSpouseAnimFlavor = activeFlavor;
			}
			ChangeAnimFlavorNative(spouse, nullptr);
		}
		StopActorMovingNative(spouse, 1.0f);
		spouse->NotifyAnimationGraphImpl("IdleStopInstant");
		spouse->SetPosition(spouseSpot, true);
		spouse->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, spouseYaw });
		SetActorRestrainedNative(spouse, true);

		if (_selectedSpouseRace) {
			VerifyNpcHeadPartsForRace(spouse, _selectedSpouseRace, "pre-SpouseLooksMenu");
		}

		// Zero FreeCamera translation & rotation speeds while Spouse LooksMenu is open so
		// FreeCameraState::UpdateMovement() introduces zero 1-frame jitter on mouse drag / WASD.
		auto* ts = FindIniSetting("fFreeCameraTranslationSpeed:Camera"sv);
		auto* rs = FindIniSetting("fFreeCameraRotationSpeed:Camera"sv);
		if (ts && rs) {
			std::scoped_lock lk(_mutex);
			if (!_hasSavedFreeCamSpeeds) {
				_savedFreeCamTransSpeed = ts->GetFloat();
				_savedFreeCamRotSpeed = rs->GetFloat();
				_hasSavedFreeCamSpeeds = true;
			}
			ts->SetFloat(0.0f);
			rs->SetFloat(0.0f);
		}

		// Switch PlayerCamera to collision-free FreeCameraState right at the proven LooksMenu #2 lens spot.
		// IMPORTANT: PlayerCharacter::Update pauses while in CameraStates::kFree, so open LooksMenu
		// immediately right here instead of waiting on a PlayerCharacter::Update delay timer!
		if (cam) {
			if (auto freeState = cam->GetState(RE::CameraStates::kFree)) {
				cam->SetState(freeState.get());
				PinSpouseFreeCamera();
				cam->Update();
			}
		}

		F4SE::log::info(
			"Staged spouse 0x{:08X} for LooksMenu (freeCam, reusedCamPos={}): spouseOrig=({:.1f},{:.1f},{:.1f}) -> spouse=({:.1f},{:.1f},{:.1f}) yaw={:.2f} | cam=({:.1f},{:.1f},{:.1f}) yaw={:.2f}; opening LooksMenu",
			spouseID, usedCamPos,
			origSpousePos.x, origSpousePos.y, origSpousePos.z,
			spouseSpot.x, spouseSpot.y, spouseSpot.z, spouseYaw,
			camSpot.x, camSpot.y, camSpot.z, camYaw);

		ShowLooksMenuNative(spouse, 1u);
	}

	void RacePicker::PinSpouseFreeCamera()
	{
		RE::NiPoint3 camPos{};
		float camYaw = 0.0f;
		{
			std::scoped_lock lk(_mutex);
			camPos = _spouseCamPos;
			camYaw = _spouseCamYaw;
		}
		auto* cam = RE::PlayerCamera::GetSingleton();
		if (!cam || !cam->currentState || cam->currentState->id != RE::CameraStates::kFree) {
			return;
		}
		auto* fc = static_cast<FreeCameraStateLayout*>(cam->currentState.get());
		fc->translation = camPos;
		fc->pitch = 0.0f;
		fc->yaw = camYaw;
		fc->upDown = RE::NiPoint2{ 0.0f, 0.0f };
		fc->leftThumbstick = RE::NiPoint2{ 0.0f, 0.0f };
		fc->rightThumbstick = RE::NiPoint2{ 0.0f, 0.0f };
		fc->worldZDirection = 0;
		fc->runInput = false;
	}

	void RacePicker::ApplySpouseBodyEditView(bool a_entering)
	{
		std::uint32_t spouseID = 0;
		RE::NiPoint3 baseSpot{};
		float baseYaw = 0.0f;
		RE::NiPoint3 baseCam{};
		{
			std::scoped_lock lk(_mutex);
			if (_stage != Stage::kWaitForSpouseLooksMenuClose) {
				return;
			}
			spouseID = _spouseActorFormID;
			baseSpot = _spouseBaseSpot;
			baseYaw = _spouseBaseYaw;
			baseCam = _spouseBaseCamPos;
		}

		auto* spouse = (spouseID != 0) ? RE::TESForm::GetFormByID<RE::Actor>(spouseID) : nullptr;
		auto* cam = RE::PlayerCamera::GetSingleton();
		if (!spouse || !cam) {
			return;
		}

		RE::NiPoint3 targetSpousePos = baseSpot;
		float targetSpouseYaw = baseYaw;
		RE::NiPoint3 targetCamPos = baseCam;
		if (a_entering) {
			// Step spouse 38u back toward the open hallway doorway (103u total sightline),
			// angle slightly 3/4 (~15 deg), and lower camera Z by 24u to frame head-to-feet cleanly.
			constexpr float kBodyStepBack = 38.0f;
			targetSpousePos = RE::NiPoint3{
				baseSpot.x - std::sin(baseYaw) * kBodyStepBack,
				baseSpot.y - std::cos(baseYaw) * kBodyStepBack,
				baseSpot.z
			};
			targetSpouseYaw = Wrap2Pi(baseYaw - 0.26f);
			targetCamPos = RE::NiPoint3{ baseCam.x, baseCam.y, baseCam.z - 24.0f };
		}
		const float targetCamYaw = Wrap2Pi(std::atan2(targetSpousePos.x - targetCamPos.x, targetSpousePos.y - targetCamPos.y));

		PlantActorInRegularStand(spouse, targetSpousePos, targetSpouseYaw);

		{
			std::scoped_lock lk(_mutex);
			_spouseCamPos = targetCamPos;
			_spouseCamYaw = targetCamYaw;
		}
		PinSpouseFreeCamera();
		cam->Update();
	}

	void RacePicker::EnforceSpouseLooksMenuView()
	{
		bool releaseLock = false;
		std::uint32_t spouseID = 0;
		{
			std::scoped_lock lk(_mutex);
			releaseLock = _transitionInputLocked;
			_transitionInputLocked = false;
			spouseID = _spouseActorFormID;
		}
		if (releaseLock) {
			if (auto* pc = RE::PlayerControls::GetSingleton()) {
				pc->blockPlayerInput = false;
			}
		}

		auto* cam = RE::PlayerCamera::GetSingleton();
		auto* spouse = (spouseID != 0) ? RE::TESForm::GetFormByID<RE::Actor>(spouseID) : nullptr;
		if (spouse) {
			RE::NiPoint3 baseSpot{};
			float baseYaw = 0.0f;
			{
				std::scoped_lock lk(_mutex);
				baseSpot = _spouseBaseSpot;
				baseYaw = _spouseBaseYaw;
			}
			// Re-plant spouse squarely on baseSpot and snap into a clean regular standing idle
			PlantActorInRegularStand(spouse, baseSpot, baseYaw);
		}
		if (cam) {
			if (!cam->currentState || cam->currentState->id != RE::CameraStates::kFree) {
				if (auto freeState = cam->GetState(RE::CameraStates::kFree)) {
					cam->SetState(freeState.get());
				}
			}
			PinSpouseFreeCamera();
			const auto stateId = cam->currentState ? static_cast<std::uint32_t>(cam->currentState->id.underlying()) : 999u;
			const RE::NiPoint3 camW = cam->cameraRoot ? cam->cameraRoot->world.translate : RE::NiPoint3{};
			const RE::NiPoint3 sPos = spouse ? spouse->data.location : RE::NiPoint3{};
			const float dist2D = std::hypot(sPos.x - camW.x, sPos.y - camW.y);
			F4SE::log::info(
				"Post-Spouse-LooksMenu-open check (stateId={}, dist2D={:.1f}u, camW=({:.1f},{:.1f},{:.1f}), spousePos=({:.1f},{:.1f},{:.1f}), camYaw={:.2f}, sYaw={:.2f})",
				stateId, dist2D,
				camW.x, camW.y, camW.z,
				sPos.x, sPos.y, sPos.z,
				_spouseCamYaw,
				spouse ? spouse->data.angle.z : 0.0f);
		}
	}

	void RacePicker::RestoreAfterSpouseLooksMenu()
	{
		std::uint32_t spouseID = 0;
		bool resumeSpouseAI = false;
		bool unhidePlayer = false;
		bool restoreThirdPerson = false;
		RE::NiPoint3 savedSpousePos{};
		float savedSpouseYaw = 0.0f;
		RE::NiPoint3 savedPlayerPos{};
		float savedPlayerYaw = 0.0f;
		RE::BGSKeyword* savedFlavor = nullptr;
		{
			std::scoped_lock lk(_mutex);
			spouseID = _spouseActorFormID;
			resumeSpouseAI = _spouseAiPaused;
			unhidePlayer = _playerHiddenForSpouse;
			restoreThirdPerson = _wasThirdPersonBeforeSpouse;
			savedSpousePos = _savedSpousePos;
			savedSpouseYaw = _savedSpouseYaw;
			savedPlayerPos = _savedPlayerPosForSpouse;
			savedPlayerYaw = _savedPlayerYawForSpouse;
			savedFlavor = _savedSpouseAnimFlavor;

			_spouseActorFormID = 0;
			_spouseAiPaused = false;
			_playerHiddenForSpouse = false;
			_spouseLooksMenuOpened = false;
			_transitionInputLocked = false;
			_savedSpouseAnimFlavor = nullptr;
		}

		// Restore Spouse back to savedSpousePos FIRST (vacating spouseSpot), then move Player back
		if (auto* spouse = (spouseID != 0) ? RE::TESForm::GetFormByID<RE::Actor>(spouseID) : nullptr) {
			if (savedFlavor) {
				ChangeAnimFlavorNative(spouse, savedFlavor);
			}
			if (resumeSpouseAI) {
				SetActorRestrainedNative(spouse, false);
			}
			spouse->SetPosition(savedSpousePos, true);
			spouse->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, savedSpouseYaw });
		}

		if (auto* player = RE::PlayerCharacter::GetSingleton()) {
			player->SetPosition(savedPlayerPos, true);
			player->SetAngleOnReference(RE::NiPoint3{ 0.0f, 0.0f, savedPlayerYaw });
			if (unhidePlayer) {
				if (auto* p3d = player->Get3D(false)) {
					p3d->SetAppCulled(false);
				}
			}
			if (player->byCharGenFlag != 0) {
				player->byCharGenFlag = 0;
			}
		}

		RestoreShoulderOffsetAfterLooksMenu();

		if (auto* cam = RE::PlayerCamera::GetSingleton()) {
			cam->heading = savedPlayerYaw;
			if (restoreThirdPerson) {
				if (auto tp = cam->GetState<RE::ThirdPersonState>()) {
					ResetThirdPersonCameraState(tp.get());
					cam->SetState(tp.get());
				}
			} else if (auto fp = cam->GetState(RE::CameraStates::kFirstPerson)) {
				cam->SetState(fp.get());
			}
		}

		if (auto* pc = RE::PlayerControls::GetSingleton()) {
			pc->blockPlayerInput = false;
		}
		if (auto* cm = RE::ControlMap::GetSingleton()) {
			cm->SetIgnoreKeyboardMouse(false);
		}
		RE::Console::ExecuteCommand("EnablePlayerControls");

		F4SE::log::info(
			"Restored spouse 0x{:08X} (aiResumed={}) and player after Spouse LooksMenu",
			spouseID, resumeSpouseAI);
	}
}
