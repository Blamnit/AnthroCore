#pragma once

namespace AnthroCore
{
	struct Vec3
	{
		float x{ 0.0f };
		float y{ 0.0f };
		float z{ 0.0f };
	};

	struct AnatomicalFingerprint
	{
		bool valid{ false };

		Vec3 eyeL{ -2.95f, 6.75f, 3.25f };
		Vec3 eyeR{ 2.95f, 6.75f, 3.25f };
		float eyeRadius{ 1.15f };

		float crownZ{ 10.65f };
		float backY{ -7.5f };
		float foreheadY{ 6.0f };
		float cheekHalfW{ 6.5f };
		float neckMinZ{ -12.0f };

		float snoutTipY{ 9.05f };
		float snoutTipZ{ 1.5f };
		float snoutLengthPastEyes{ 0.0f };
		float snoutHalfW{ 2.0f };

		bool hasProtrudingEars{ false };
		std::uint32_t earVertCount{ 0 };
		Vec3 earLCenter{};
		Vec3 earRCenter{};
		float earMaxZ{ 10.65f };
		float earMaxX{ 6.5f };

		std::uint32_t headVertCount{ 0 };
	};

	// Reads any Fallout 4 NIF via BSResourceNiBinaryStream (works transparently on loose files and BA2s)
	// and extracts all BSTriShape/BSSubIndexTriShape vertices normalized to Head-relative coordinates.
	bool ReadNifVerticesHeadSpace(std::string_view a_virtualPath, std::vector<Vec3>& a_outVerts);

	// Computes an AnatomicalFingerprint directly from a race's Head NIF and optional Eyes NIF.
	AnatomicalFingerprint AnalyzeHeadAndEyes(
		std::string_view a_headNifPath,
		std::string_view a_eyesNifPath);
}
