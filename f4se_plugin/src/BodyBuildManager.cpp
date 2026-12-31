#include "BodyBuildManager.h"

namespace AnthroCore
{
	namespace
	{
		std::string ToLowerStr(std::string_view a_sv)
		{
			std::string out(a_sv);
			for (char& c : out) {
				c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			}
			return out;
		}

		bool ContainsAny(const std::string& a_haystack, std::initializer_list<const char*> a_tokens)
		{
			for (const char* tok : a_tokens) {
				if (a_haystack.find(tok) != std::string::npos) {
					return true;
				}
			}
			return false;
		}

		std::optional<std::string> ExtractXmlAttr(std::string_view a_tag, std::string_view a_attr)
		{
			const std::string needle = std::string(a_attr) + "=\"";
			const auto pos = a_tag.find(needle);
			if (pos == std::string_view::npos) {
				return std::nullopt;
			}
			const auto start = pos + needle.size();
			const auto end = a_tag.find('"', start);
			if (end == std::string_view::npos) {
				return std::nullopt;
			}
			return std::string(a_tag.substr(start, end - start));
		}

		void AppendScaled(
			std::vector<SliderOffset>& a_dst,
			std::initializer_list<std::pair<const char*, float>> a_items,
			float a_scale)
		{
			if (std::fabs(a_scale) < 1e-4f) {
				return;
			}
			for (const auto& [name, val] : a_items) {
				const float sv = std::clamp(val * a_scale, -2.0f, 2.0f);
				if (std::fabs(sv) >= 1e-3f) {
					a_dst.push_back({ name, sv });
				}
			}
		}

		std::string InferArchetype(std::string_view a_edid, std::string_view a_fullName)
		{
			const std::string combined = ToLowerStr(a_edid) + " " + ToLowerStr(a_fullName);
			if (ContainsAny(combined, { "bear", "bruin", "boar", "razorback", "hog", "bull", "bison" })) {
				return "bruin";
			}
			if (ContainsAny(combined, { "opossum", "possum", "mouse", "rat", "squirrel", "rabbit", "bunny", "bat", "marten", "mink", "weasel" })) {
				return "petite";
			}
			if (ContainsAny(combined, { "raccoon", "badger", "beaver", "groundhog", "woodchuck", "wolverine", "otter" })) {
				return "plush";
			}
			if (ContainsAny(combined, { "skunk" })) {
				return "curvy";
			}
			if (ContainsAny(combined, { "deer", "elk", "horse", "equine", "cheetah", "fox", "vulpine" })) {
				return "slender";
			}
			if (ContainsAny(combined, { "lion", "tiger", "jaguar", "cougar", "leopard", "wolf", "lupine", "hyena", "dobermann", "gshep", "hellhound" })) {
				return "athletic";
			}
			return "neutral";
		}
	}

	bool BodyBuildManager::LoadBodySlideXmlPreset(
		const std::filesystem::path& a_xmlPath,
		RaceBuildProfile& a_outProfile,
		float a_globalScale)
	{
		if (!std::filesystem::exists(a_xmlPath)) {
			return false;
		}
		std::ifstream in(a_xmlPath);
		if (!in) {
			return false;
		}

		a_outProfile = RaceBuildProfile{};
		a_outProfile.archetype = a_xmlPath.stem().string();
		a_outProfile.source = "xml_preset";

		std::unordered_map<std::string, float> bigSliders;
		std::unordered_map<std::string, float> smallSliders;
		std::string line;
		while (std::getline(in, line)) {
			std::string_view sv(line);
			if (sv.find("<AnthroCore") != std::string_view::npos) {
				if (auto h = ExtractXmlAttr(sv, "height")) {
					try {
						a_outProfile.heightScale = std::clamp(std::stof(*h), 0.70f, 1.35f);
					} catch (...) {}
				}
			}
			if (sv.find("<SetSlider") == std::string_view::npos) {
				continue;
			}
			auto name = ExtractXmlAttr(sv, "name");
			auto value = ExtractXmlAttr(sv, "value");
			if (!name || !value || name->empty()) {
				continue;
			}
			auto sizeAttr = ExtractXmlAttr(sv, "size");
			float pct = 0.0f;
			try {
				pct = std::stof(*value);
			} catch (...) {
				continue;
			}
			// BodySlide XML stores percentages (-100..100); FO4 f4ee uses -1.0..1.0
			const float morphVal = std::clamp((pct / 100.0f) * a_globalScale, -2.0f, 2.0f);
			if (sizeAttr && ToLowerStr(*sizeAttr) == "small") {
				smallSliders[*name] = morphVal;
			} else {
				bigSliders[*name] = morphVal;
			}
		}

		const auto& chosen = !bigSliders.empty() ? bigSliders : smallSliders;
		for (const auto& [k, v] : chosen) {
			if (std::fabs(v) >= 1e-3f) {
				a_outProfile.femaleMorphs.push_back({ k, v });
				a_outProfile.maleMorphs.push_back({ k, v });
			}
		}
		return !a_outProfile.femaleMorphs.empty() || std::fabs(a_outProfile.heightScale - 1.0f) > 1e-3f;
	}

	RaceBuildProfile BodyBuildManager::ResolveForRace(
		std::string_view a_raceEdid,
		std::string_view a_raceFullName,
		float a_globalScale) const
	{
		RaceBuildProfile prof{};

		// 1. Check optional user-dropped BodySlide XML preset for this exact Race EditorID
		if (!a_raceEdid.empty()) {
			const std::filesystem::path xmlPath =
				std::filesystem::path("Data/F4SE/Plugins/AnthroCore/presets") / (std::string(a_raceEdid) + ".xml");
			if (LoadBodySlideXmlPreset(xmlPath, prof, a_globalScale)) {
				return prof;
			}
		}

		// 2. Fallback to race-agnostic semantic archetype (CBBE/Reduced + Fusion Girl + BodyTalk sliders)
		const std::string arch = InferArchetype(a_raceEdid, a_raceFullName);
		prof.archetype = arch;
		prof.source = (arch == "neutral") ? "neutral" : "archetype";

		if (arch == "bruin") {
			prof.heightScale = 1.08f;
			AppendScaled(prof.femaleMorphs, {
				// CBBE / CBBE Reduced
				{ "ShoulderWidth", 0.50f }, { "ChestWidth", 0.40f }, { "ChestDepth", 0.30f },
				{ "BigTorso", 0.35f }, { "Back", 0.30f }, { "Arms", 0.35f }, { "ForearmSize", 0.30f },
				{ "MuscularArms", 0.45f }, { "MuscularLegs", 0.40f }, { "ChubbyWaist", 0.25f },
				{ "WideWaistLine", 0.35f }, { "Thighs", 0.30f }, { "CalfSize", 0.25f }, { "Hips", 0.25f },
				// Fusion Girl Reduced equivalents (ignored cleanly if absent from .tri)
				{ "Shoulders", 0.45f }, { "UpperTorso", 0.35f }, { "Biceps", 0.35f },
				{ "Forearms", 0.30f }, { "TorsoMuscles", 0.40f }, { "Calves", 0.25f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "ShoulderWidth", 0.55f }, { "ChestWidth", 0.45f }, { "MuscleArms", 0.50f },
				{ "MuscleChest", 0.45f }, { "MuscleLegs", 0.45f }, { "WaistWidth", 0.35f }, { "Thighs", 0.35f },
			}, a_globalScale);
		} else if (arch == "petite") {
			prof.heightScale = 0.92f;
			AppendScaled(prof.femaleMorphs, {
				// CBBE / CBBE Reduced
				{ "ShoulderWidth", -0.35f }, { "ChestWidth", -0.25f }, { "Arms", -0.25f },
				{ "LegsThin", 0.35f }, { "SlimThighs", 0.35f }, { "Waist", 0.20f }, { "BreastsSmall", 0.20f },
				// Fusion Girl Reduced equivalents
				{ "Shoulders", -0.35f }, { "UpperTorso", -0.25f }, { "Thighs", -0.25f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "ShoulderWidth", -0.30f }, { "ChestWidth", -0.25f }, { "WaistWidth", -0.20f }, { "Thighs", -0.20f },
			}, a_globalScale);
		} else if (arch == "plush") {
			prof.heightScale = 0.96f;
			AppendScaled(prof.femaleMorphs, {
				// CBBE / CBBE Reduced
				{ "ChubbyWaist", 0.30f }, { "ChubbyArms", 0.20f }, { "ChubbyLegs", 0.25f },
				{ "Belly", 0.18f }, { "Hips", 0.25f }, { "RoundAss", 0.25f }, { "ForearmSize", 0.15f },
				// Fusion Girl Reduced equivalents
				{ "Waist", -0.20f }, { "Thighs", 0.20f }, { "Butt", 0.25f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "WaistWidth", 0.25f }, { "Belly", 0.25f }, { "Thighs", 0.20f },
			}, a_globalScale);
		} else if (arch == "curvy") {
			prof.heightScale = 0.95f;
			AppendScaled(prof.femaleMorphs, {
				// CBBE / CBBE Reduced
				{ "ShoulderWidth", -0.20f }, { "Waist", 0.20f }, { "Hips", 0.40f },
				{ "HipUpperWidth", 0.30f }, { "BigButt", 0.35f }, { "ChubbyButt", 0.25f }, { "Thighs", 0.30f },
				// Fusion Girl Reduced equivalents
				{ "Shoulders", -0.20f }, { "Butt", 0.35f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "ShoulderWidth", -0.15f }, { "Thighs", 0.25f }, { "WaistWidth", 0.10f },
			}, a_globalScale);
		} else if (arch == "slender") {
			prof.heightScale = 1.05f;
			AppendScaled(prof.femaleMorphs, {
				{ "ShoulderWidth", -0.15f }, { "LegsThin", 0.30f }, { "SlimThighs", 0.30f },
				{ "TummyTuck", 0.25f }, { "Arms", -0.15f },
				{ "Shoulders", -0.15f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "WaistWidth", -0.20f }, { "Thighs", -0.15f },
			}, a_globalScale);
		} else if (arch == "athletic") {
			prof.heightScale = 1.04f;
			AppendScaled(prof.femaleMorphs, {
				{ "ShoulderWidth", 0.20f }, { "MuscularArms", 0.30f }, { "MuscularLegs", 0.30f },
				{ "MuscularButt", 0.25f }, { "TummyTuck", 0.20f },
				{ "Shoulders", 0.20f }, { "TorsoMuscles", 0.25f },
			}, a_globalScale);
			AppendScaled(prof.maleMorphs, {
				{ "ShoulderWidth", 0.25f }, { "MuscleArms", 0.35f }, { "MuscleChest", 0.30f }, { "MuscleLegs", 0.30f },
			}, a_globalScale);
		}

		// Scale height delta linearly by a_globalScale around 1.0
		prof.heightScale = std::clamp(1.0f + (prof.heightScale - 1.0f) * a_globalScale, 0.75f, 1.30f);
		return prof;
	}
}
