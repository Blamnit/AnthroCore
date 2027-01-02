#include "RuntimeController.h"

namespace AnthroCore
{
	namespace
	{
		// FO4 Headgear biped slot indices (slotNum = 30 + idx):
		//  0 = Slot 30 (HeadTop), 1 = Slot 31 (Hair / Full Hood), 16 = Slot 46 (Headband),
		// 17 = Slot 47 (Eyes / Glasses), 18 = Slot 48 (Beard), 19 = Slot 49 (Mouth / Mask)
		constexpr std::array<std::uint32_t, 6> kHeadgearSlotIndices = { 0u, 1u, 16u, 17u, 18u, 19u };

		bool IsActorGibbedOrDisintegrated(const RE::Actor* a_actor) noexcept
		{
			if (!a_actor || !a_actor->IsDead(false)) {
				return false;
			}
			const auto stage = static_cast<std::int32_t>(a_actor->criticalStage.underlying());
			// Disintegrate / goo / ash pile stages (>= 1)
			if (stage > 0) {
				return true;
			}
			// If torso 3D node was hidden/gibbed during Bloody Mess
			if (a_actor->currentProcess && a_actor->currentProcess->middleHigh) {
				const auto* torso = a_actor->currentProcess->middleHigh->torsoNode;
				if (torso && torso->GetAppCulled()) {
					return true;
				}
			}
			return false;
		}
	}

	void RuntimeController::InstallSinks()
	{
		if (_sinksInstalled) {
			return;
		}
		if (auto* eq = RE::EquipEventSource::GetSingleton()) {
			eq->RegisterSink(static_cast<RE::BSTEventSink<RE::TESEquipEvent>*>(this));
		}
		if (auto* death = RE::TESDeathEvent::GetEventSource()) {
			death->RegisterSink(static_cast<RE::BSTEventSink<RE::TESDeathEvent>*>(this));
		}
		_sinksInstalled = true;
		F4SE::log::info("Installed AnthroCore runtime event sinks (Equip + Death)");
	}

	void RuntimeController::ClearRuntimeState()
	{
		std::scoped_lock lk(_mutex);
		_manualTailHidden.clear();
		_loggedUnrefittedPairs.clear();
		_npcSweepAccum = 0.0f;
	}

	void RuntimeController::SetManualTailHidden(std::uint32_t a_actorFormID, bool a_hidden)
	{
		std::scoped_lock lk(_mutex);
		if (a_hidden) {
			_manualTailHidden.insert(a_actorFormID);
		} else {
			_manualTailHidden.erase(a_actorFormID);
		}
	}

	bool RuntimeController::IsManualTailHidden(std::uint32_t a_actorFormID) const
	{
		std::scoped_lock lk(_mutex);
		return _manualTailHidden.contains(a_actorFormID);
	}

	RE::BSEventNotifyControl RuntimeController::ProcessEvent(
		const RE::TESEquipEvent& a_event,
		RE::BSTEventSource<RE::TESEquipEvent>*)
	{
		if (!a_event.isEquip || !a_event.a) {
			return RE::BSEventNotifyControl::kContinue;
		}
		const auto* dr = RaceRegistry::GetSingleton().FindRace(a_event.a->race);
		if (!dr) {
			return RE::BSEventNotifyControl::kContinue;
		}
		InspectEquippedHeadgear(a_event.a, *dr);
		return RE::BSEventNotifyControl::kContinue;
	}

	RE::BSEventNotifyControl RuntimeController::ProcessEvent(
		const RE::TESDeathEvent& a_event,
		RE::BSTEventSource<RE::TESDeathEvent>*)
	{
		if (!a_event.actorDying) {
			return RE::BSEventNotifyControl::kContinue;
		}
		if (auto* actor = a_event.actorDying->As<RE::Actor>()) {
			UpdateActor(actor);
		}
		return RE::BSEventNotifyControl::kContinue;
	}

	void RuntimeController::UpdateOnMainThread(float a_delta)
	{
		if (a_delta <= 0.0f || a_delta > 0.5f) {
			return;
		}
		if (auto* ui = RE::UI::GetSingleton(); ui && ui->menuMode) {
			return;
		}

		_npcSweepAccum += a_delta;

		// Always update player every frame for crisp PA/tail responsiveness
		if (auto* player = RE::PlayerCharacter::GetSingleton()) {
			UpdateActor(player);
		}

		// Sweep nearby high-process anthro NPCs at ~10 Hz (zero frame-time cost)
		if (_npcSweepAccum >= 0.10f) {
			_npcSweepAccum = 0.0f;
			if (auto* pl = RE::ProcessLists::GetSingleton()) {
				for (const auto& handle : pl->highActorHandles) {
					auto ptr = handle.get();
					if (auto* actor = ptr.get()) {
						UpdateActor(actor);
					}
				}
			}
		}
	}

	void RuntimeController::UpdateActor(RE::Actor* a_actor)
	{
		if (!a_actor || !a_actor->biped) {
			return;
		}
		const auto& reg = RaceRegistry::GetSingleton();
		const auto* dr = reg.FindRace(a_actor->race);
		if (!dr && a_actor->GetNPC()) {
			// Inside Power Armor, actor->race and npc->formRace become PowerArmorRace (0x0001D31E),
			// while the actor's true species is preserved in npc->originalRace (and pc->charGenRace).
			dr = reg.FindRace(a_actor->GetNPC()->originalRace);
			if (!dr) {
				dr = reg.FindRace(a_actor->GetNPC()->formRace);
			}
		}
		if (!dr && a_actor == RE::PlayerCharacter::GetSingleton()) {
			dr = reg.FindRace(RE::PlayerCharacter::GetSingleton()->charGenRace);
		}
		if (!dr || dr->tailSlotIndices.empty()) {
			return;
		}

		const auto& cfg = reg.GetConfig();
		const bool inPA = cfg.enableTailPowerArmorHide && RE::PowerArmor::ActorInPowerArmor(*a_actor);
		const bool gibbed = cfg.enableTailGibHide && IsActorGibbedOrDisintegrated(a_actor);
		const bool manualHide = IsManualTailHidden(a_actor->GetFormID());
		const bool shouldHide = inPA || gibbed || manualHide;

		auto* biped = a_actor->biped.get();
		for (std::uint32_t slotIdx : dr->tailSlotIndices) {
			if (slotIdx >= static_cast<std::uint32_t>(RE::BIPED_OBJECT::kEditorCount)) {
				continue;
			}
			auto& bipObj = biped->object[slotIdx];
			auto* node = bipObj.partClone.get();
			if (!node) {
				continue;
			}

			// Respect non-skin equipped items (e.g., backpacks sharing Slot 58): only cull if this slot holds the race's skin tail!
			const bool isSkinTail = (bipObj.parent.object == dr->race->formSkin);
			if (!isSkinTail) {
				continue;
			}

			if (node->GetAppCulled() != shouldHide) {
				node->SetAppCulled(shouldHide);
			}
		}
	}

	void RuntimeController::InspectEquippedHeadgear(RE::Actor* a_actor, const DiscoveredRace& a_race)
	{
		const auto& reg = RaceRegistry::GetSingleton();
		if (!reg.GetConfig().enableUnrefittedHeadgearLog || !a_actor->biped) {
			return;
		}
		auto* humanRace = reg.GetHumanRace();
		auto* biped = a_actor->biped.get();

		for (std::uint32_t slotIdx : kHeadgearSlotIndices) {
			const auto& bipObj = biped->object[slotIdx];
			const auto* armo = bipObj.parent.object ? bipObj.parent.object->As<RE::TESObjectARMO>() : nullptr;
			const auto* arma = bipObj.armorAddon;
			if (!armo || !arma) continue;

			// If this headgear is still using the generic HumanRace ARMA (not a race-specific refitted ARMA),
			// log it once so AnthroCore_Refitter can prioritize user-worn modded headgear!
			const bool isUnrefitted = (arma->formRace == humanRace);
			if (!isUnrefitted) continue;

			const std::uint64_t pairKey = (static_cast<std::uint64_t>(a_race.formID) << 32) | armo->GetFormID();
			{
				std::scoped_lock lk(_mutex);
				if (!_loggedUnrefittedPairs.insert(pairKey).second) {
					continue;
				}
			}

			const char* armoName = armo->GetFullName();
			const char* modFile = (armo->GetFile(0) && armo->GetFile(0)->filename[0]) ? armo->GetFile(0)->filename : "Unknown";
			F4SE::log::info(
				"Unrefitted headgear worn by {} [slot {}]: '{}' (0x{:08X}, {}) -> run AnthroCore refitter to custom-fit",
				a_race.edid,
				30u + slotIdx,
				armoName ? armoName : "",
				armo->GetFormID(),
				modFile);

			// Diagnostic dump of live ARMO::modelArray so any injection/priority/index mismatch is immediately visible
			const std::uint32_t parentRaceID = (a_race.race && a_race.race->armorParentRace)
				? a_race.race->armorParentRace->GetFormID()
				: 0u;
			std::string dump = fmt::format(
				"  ARMO diag: armoIdx={} activeArma=0x{:08X} actorRace=0x{:08X} armorParent=0x{:08X} modelArray[{}]:",
				armo->armorData.index,
				arma->GetFormID(),
				a_race.formID,
				parentRaceID,
				armo->modelArray.size());
			for (std::uint32_t mi = 0; mi < armo->modelArray.size(); ++mi) {
				const auto& ent = armo->modelArray[mi];
				const auto* ea = ent.armorAddon;
				if (!ea) {
					dump += fmt::format(" [{}]=null", mi);
					continue;
				}
				const std::uint32_t rID = ea->formRace ? ea->formRace->GetFormID() : 0u;
				const char* rEd = (ea->formRace && ea->formRace->formEditorID.c_str()) ? ea->formRace->formEditorID.c_str() : "?";
				dump += fmt::format(
					" [{}](idx={},arma=0x{:08X},race=0x{:08X}:{},addRaces={},prio={}/{},slots=0x{:X},m='{}',f='{}')",
					mi,
					ent.index,
					ea->GetFormID(),
					rID,
					rEd,
					ea->additionalRaces.size(),
					static_cast<int>(ea->data.priorities[0]),
					static_cast<int>(ea->data.priorities[1]),
					ea->BGSBipedObjectForm::GetFilledSlots(),
					ea->bipedModel[0].model.c_str() ? ea->bipedModel[0].model.c_str() : "",
					ea->bipedModel[1].model.c_str() ? ea->bipedModel[1].model.c_str() : "");
			}
			F4SE::log::info("{}", dump);
		}
	}
}
