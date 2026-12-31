#include "NifAnatomy.h"

namespace AnthroCore
{
	namespace
	{
		constexpr float kVanillaEyeX = 2.95f;
		constexpr float kVanillaEyeY = 6.75f;
		constexpr float kVanillaEyeZ = 3.25f;
		constexpr float kVanillaHeadWorldZ = 120.84f;
		constexpr std::uint32_t kVfFullPrec = 1u << 10;

		std::string NormalizeMeshPath(std::string_view a_raw)
		{
			std::string s;
			s.reserve(a_raw.size() + 8);
			for (char c : a_raw) {
				s.push_back(c == '/' ? '\\' : c);
			}
			while (!s.empty() && s.front() == '\\') {
				s.erase(s.begin());
			}
			std::string lower = s;
			for (char& c : lower) {
				c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			}
			if (lower.rfind("meshes\\", 0) != 0) {
				s = "meshes\\" + s;
			}
			return s;
		}

		float HalfToFloat(std::uint16_t a_h) noexcept
		{
			const std::uint32_t sign = static_cast<std::uint32_t>(a_h & 0x8000u) << 16;
			const std::uint32_t exp = (a_h & 0x7C00u) >> 10;
			const std::uint32_t mant = (a_h & 0x03FFu);
			std::uint32_t bits = 0;

			if (exp == 0) {
				if (mant == 0) {
					bits = sign;
				} else {
					std::uint32_t m = mant;
					std::int32_t e = -14;
					while ((m & 0x0400u) == 0) {
						m <<= 1;
						--e;
					}
					m &= 0x03FFu;
					bits = sign | (static_cast<std::uint32_t>(e + 127) << 23) | (m << 13);
				}
			} else if (exp == 31) {
				bits = sign | 0x7F800000u | (mant << 13);
			} else {
				bits = sign | ((exp + 112u) << 23) | (mant << 13);
			}

			float out = 0.0f;
			std::memcpy(&out, &bits, sizeof(float));
			return out;
		}

		template <class T>
		bool ReadVal(const std::vector<std::uint8_t>& a_buf, std::size_t& a_pos, T& a_out)
		{
			if (a_pos + sizeof(T) > a_buf.size()) {
				return false;
			}
			std::memcpy(&a_out, a_buf.data() + a_pos, sizeof(T));
			a_pos += sizeof(T);
			return true;
		}

		float Percentile(std::vector<float>& a_vals, float a_pct)
		{
			if (a_vals.empty()) {
				return 0.0f;
			}
			const float clamped = std::clamp(a_pct, 0.0f, 1.0f);
			const auto idx = static_cast<std::size_t>(clamped * static_cast<float>(a_vals.size() - 1));
			std::nth_element(a_vals.begin(), a_vals.begin() + idx, a_vals.end());
			return a_vals[idx];
		}

		bool ReadStreamBytes(const std::string& a_path, std::vector<std::uint8_t>& a_out)
		{
			RE::BSResourceNiBinaryStream stream(a_path);
			if (!stream.good()) {
				return false;
			}

			a_out.clear();
			std::array<std::uint8_t, 16384> chunk{};
			while (true) {
				const std::size_t got = stream.DoRead(chunk.data(), chunk.size());
				if (got == 0) {
					break;
				}
				a_out.insert(a_out.end(), chunk.begin(), chunk.begin() + got);
				if (a_out.size() > 64u * 1024u * 1024u) {
					return false;
				}
			}
			return !a_out.empty();
		}
	}

	bool ReadNifVerticesHeadSpace(std::string_view a_virtualPath, std::vector<Vec3>& a_outVerts)
	{
		a_outVerts.clear();
		if (a_virtualPath.empty()) {
			return false;
		}

		std::vector<std::uint8_t> raw;
		const std::string path = NormalizeMeshPath(a_virtualPath);
		if (!ReadStreamBytes(path, raw)) {
			return false;
		}

		// Header string terminated by '\n'
		std::size_t p = 0;
		while (p < raw.size() && raw[p] != '\n') {
			++p;
		}
		if (p >= raw.size()) {
			return false;
		}
		++p;

		std::uint32_t version = 0;
		std::uint8_t endian = 0;
		std::uint32_t userVersion = 0;
		std::uint32_t numBlocks = 0;
		std::uint32_t userVersion2 = 0;
		if (!ReadVal(raw, p, version) || !ReadVal(raw, p, endian) || !ReadVal(raw, p, userVersion) ||
			!ReadVal(raw, p, numBlocks) || !ReadVal(raw, p, userVersion2)) {
			return false;
		}
		if (numBlocks == 0 || numBlocks > 50000) {
			return false;
		}

		// Export info strings: 4 sized-byte strings in FO4 (BS 130+), 3 in earlier versions
		const int numExportStrings = (userVersion2 >= 130u) ? 4 : 3;
		for (int i = 0; i < numExportStrings; ++i) {
			std::uint8_t slen = 0;
			if (!ReadVal(raw, p, slen) || p + slen > raw.size()) {
				return false;
			}
			p += slen;
		}

		std::uint16_t numBlockTypes = 0;
		if (!ReadVal(raw, p, numBlockTypes)) {
			return false;
		}
		std::vector<std::string> blockTypes(numBlockTypes);
		for (std::uint16_t i = 0; i < numBlockTypes; ++i) {
			std::uint32_t blen = 0;
			if (!ReadVal(raw, p, blen) || p + blen > raw.size()) {
				return false;
			}
			blockTypes[i].assign(reinterpret_cast<const char*>(raw.data() + p), blen);
			p += blen;
		}

		std::vector<std::uint16_t> blockTypeIdx(numBlocks);
		for (std::uint32_t i = 0; i < numBlocks; ++i) {
			if (!ReadVal(raw, p, blockTypeIdx[i])) {
				return false;
			}
		}

		std::vector<std::uint32_t> blockSizes(numBlocks);
		for (std::uint32_t i = 0; i < numBlocks; ++i) {
			if (!ReadVal(raw, p, blockSizes[i])) {
				return false;
			}
		}

		// String table
		std::uint32_t numStrings = 0;
		std::uint32_t maxStrLen = 0;
		if (!ReadVal(raw, p, numStrings) || !ReadVal(raw, p, maxStrLen)) {
			return false;
		}
		for (std::uint32_t i = 0; i < numStrings; ++i) {
			std::uint32_t slen = 0;
			if (!ReadVal(raw, p, slen) || p + slen > raw.size()) {
				return false;
			}
			p += slen;
		}

		// Groups
		std::uint32_t numGroups = 0;
		if (!ReadVal(raw, p, numGroups) || p + static_cast<std::size_t>(numGroups) * 4 > raw.size()) {
			return false;
		}
		p += static_cast<std::size_t>(numGroups) * 4;

		// Walk blocks and extract BSTriShape / BSSubIndexTriShape vertex clouds
		for (std::uint32_t bi = 0; bi < numBlocks; ++bi) {
			const std::size_t blockStart = p;
			const std::size_t blockEnd = blockStart + blockSizes[bi];
			if (blockEnd > raw.size()) {
				break;
			}
			p = blockEnd;

			if (blockTypeIdx[bi] >= blockTypes.size()) {
				continue;
			}
			const auto& btype = blockTypes[blockTypeIdx[bi]];
			if (btype != "BSTriShape" && btype != "BSSubIndexTriShape") {
				continue;
			}

			std::size_t bp = blockStart;
			std::int32_t nameIdx = 0;
			std::uint32_t numExtra = 0;
			if (!ReadVal(raw, bp, nameIdx) || !ReadVal(raw, bp, numExtra)) {
				continue;
			}
			bp += static_cast<std::size_t>(numExtra) * 4;
			// ctrl(4) + flags(4) + trans(12) + rot(36) + scale(4) + coll(4) + bsphere(16) + skin(4) + shader(4) + alpha(4) = 92 bytes
			bp += 92;

			std::uint64_t vdesc = 0;
			std::uint32_t numTris = 0;
			std::uint16_t numVerts = 0;
			std::uint32_t dataSize = 0;
			if (!ReadVal(raw, bp, vdesc) || !ReadVal(raw, bp, numTris) ||
				!ReadVal(raw, bp, numVerts) || !ReadVal(raw, bp, dataSize)) {
				continue;
			}

			const std::size_t vsize = static_cast<std::size_t>(vdesc & 0xFu) * 4u;
			const std::uint32_t vflags = static_cast<std::uint32_t>((vdesc >> 44) & 0xFFFu);
			const bool fullPrec = (vflags & kVfFullPrec) != 0;
			if (vsize < (fullPrec ? 12u : 6u) || numVerts == 0 || dataSize == 0) {
				continue;
			}
			if (bp + static_cast<std::size_t>(numVerts) * vsize > blockEnd) {
				continue;
			}

			std::vector<Vec3> shapeVerts;
			shapeVerts.reserve(numVerts);
			std::vector<float> zSamples;
			zSamples.reserve(numVerts);

			for (std::uint16_t vi = 0; vi < numVerts; ++vi) {
				const std::size_t vp = bp + static_cast<std::size_t>(vi) * vsize;
				Vec3 pt{};
				if (fullPrec) {
					std::memcpy(&pt.x, raw.data() + vp, 4);
					std::memcpy(&pt.y, raw.data() + vp + 4, 4);
					std::memcpy(&pt.z, raw.data() + vp + 8, 4);
				} else {
					std::uint16_t hx = 0, hy = 0, hz = 0;
					std::memcpy(&hx, raw.data() + vp, 2);
					std::memcpy(&hy, raw.data() + vp + 2, 2);
					std::memcpy(&hz, raw.data() + vp + 4, 2);
					pt.x = HalfToFloat(hx);
					pt.y = HalfToFloat(hy);
					pt.z = HalfToFloat(hz);
				}
				if (std::isfinite(pt.x) && std::isfinite(pt.y) && std::isfinite(pt.z)) {
					shapeVerts.push_back(pt);
					zSamples.push_back(pt.z);
				}
			}

			if (!shapeVerts.empty()) {
				const float medZ = Percentile(zSamples, 0.5f);
				if (medZ > 60.0f) {
					for (auto& pt : shapeVerts) {
						pt.z -= kVanillaHeadWorldZ;
					}
				}
				a_outVerts.insert(a_outVerts.end(), shapeVerts.begin(), shapeVerts.end());
			}
		}

		return a_outVerts.size() >= 16;
	}

	AnatomicalFingerprint AnalyzeHeadAndEyes(
		std::string_view a_headNifPath,
		std::string_view a_eyesNifPath)
	{
		AnatomicalFingerprint fp{};
		std::vector<Vec3> headV;
		if (!ReadNifVerticesHeadSpace(a_headNifPath, headV) || headV.size() < 50) {
			return fp;
		}
		fp.valid = true;
		fp.headVertCount = static_cast<std::uint32_t>(headV.size());

		// 1. Exact Eye Centers from Eyes.nif
		std::vector<Vec3> eyeV;
		if (!a_eyesNifPath.empty() && ReadNifVerticesHeadSpace(a_eyesNifPath, eyeV)) {
			Vec3 sumL{}, sumR{};
			std::uint32_t cntL = 0, cntR = 0;
			for (const auto& p : eyeV) {
				if (p.x < 0.0f) {
					sumL.x += p.x; sumL.y += p.y; sumL.z += p.z; ++cntL;
				} else if (p.x > 0.0f) {
					sumR.x += p.x; sumR.y += p.y; sumR.z += p.z; ++cntR;
				}
			}
			if (cntL >= 4 && cntR >= 4) {
				fp.eyeL = { sumL.x / cntL, sumL.y / cntL, sumL.z / cntL };
				fp.eyeR = { sumR.x / cntR, sumR.y / cntR, sumR.z / cntR };
				std::vector<float> rads;
				rads.reserve(eyeV.size());
				for (const auto& p : eyeV) {
					const Vec3& c = (p.x < 0.0f) ? fp.eyeL : fp.eyeR;
					const float dx = p.x - c.x, dy = p.y - c.y, dz = p.z - c.z;
					rads.push_back(std::sqrt(dx * dx + dy * dy + dz * dz));
				}
				fp.eyeRadius = Percentile(rads, 0.5f);
			}
		}

		const float eyeY = 0.5f * (fp.eyeL.y + fp.eyeR.y);
		const float eyeZ = 0.5f * (fp.eyeL.z + fp.eyeR.z);
		const float eyeAbsX = 0.5f * (std::fabs(fp.eyeL.x) + std::fabs(fp.eyeR.x));

		// 2. Cranium dome measurements (midline strips exclude ears)
		std::vector<float> crownZs, backYs, foreYs, sideXs, allZs;
		allZs.reserve(headV.size());
		float minZ = 1e9f;
		for (const auto& p : headV) {
			allZs.push_back(p.z);
			if (p.z < minZ) minZ = p.z;
			const float ax = std::fabs(p.x);
			if (ax < 2.2f && p.y > -5.0f && p.y < 4.5f && p.z > eyeZ) {
				crownZs.push_back(p.z);
			}
			if (p.y > -2.5f && p.y < eyeY && p.z > eyeZ - 5.5f && p.z < eyeZ + 2.2f) {
				sideXs.push_back(ax);
			}
		}
		fp.neckMinZ = minZ;
		fp.crownZ = crownZs.empty() ? Percentile(allZs, 0.95f) : Percentile(crownZs, 0.99f);
		fp.cheekHalfW = sideXs.empty() ? 6.5f : Percentile(sideXs, 0.99f);

		for (const auto& p : headV) {
			const float ax = std::fabs(p.x);
			if (ax < 3.0f && p.z > 0.0f && p.z < fp.crownZ) {
				backYs.push_back(p.y);
			}
			if (ax < 2.0f && p.z >= eyeZ + 2.2f && p.z < fp.crownZ - 0.5f && p.y > 0.0f) {
				foreYs.push_back(p.y);
			}
		}
		fp.backY = backYs.empty() ? -7.5f : Percentile(backYs, 0.01f);
		fp.foreheadY = foreYs.empty() ? (eyeY - 0.5f) : Percentile(foreYs, 0.95f);

		// 3. Snout envelope
		const float snoutXLim = std::max(eyeAbsX * 1.4f, 4.5f);
		std::vector<Vec3> snoutV;
		std::vector<float> snoutYs;
		for (const auto& p : headV) {
			if (p.y > eyeY + 0.6f && p.z < eyeZ + 1.2f && p.z > eyeZ - 6.5f && std::fabs(p.x) < snoutXLim) {
				snoutV.push_back(p);
				snoutYs.push_back(p.y);
			}
		}
		if (!snoutYs.empty()) {
			fp.snoutTipY = Percentile(snoutYs, 0.995f);
			std::vector<float> tipZs, midXs;
			const float midY = 0.5f * (eyeY + fp.snoutTipY);
			for (const auto& p : snoutV) {
				if (p.y >= fp.snoutTipY - 0.7f) tipZs.push_back(p.z);
				if (p.y >= midY - 0.8f && p.y <= midY + 0.8f) midXs.push_back(std::fabs(p.x));
			}
			fp.snoutTipZ = tipZs.empty() ? (eyeZ - 1.5f) : Percentile(tipZs, 0.5f);
			fp.snoutHalfW = midXs.empty() ? 2.0f : Percentile(midXs, 0.95f);
		}
		fp.snoutLengthPastEyes = std::max(0.0f, fp.snoutTipY - eyeY);

		// 4. Cranial ellipsoid subtraction for bilateral protruding ears
		const float foreRef = std::min(fp.foreheadY, eyeY - 0.2f);
		const float cy = 0.5f * (fp.backY + foreRef);
		const float ry = std::max(0.5f * (foreRef - fp.backY) + 0.9f, 6.2f);
		const float cz = 0.5f * ((eyeZ - 1.0f) + fp.crownZ);
		const float rz = std::max(0.5f * (fp.crownZ - (eyeZ - 1.0f)) + 0.35f, 5.2f);

		std::vector<float> templeXs;
		for (const auto& p : headV) {
			if (p.y > fp.backY + 1.5f && p.y < eyeY - 1.0f && p.z > eyeZ + 0.5f && p.z < fp.crownZ - 1.0f) {
				templeXs.push_back(std::fabs(p.x));
			}
		}
		const float rx = std::clamp((templeXs.empty() ? 5.0f : Percentile(templeXs, 0.75f)) + 0.85f, 4.8f, 6.8f);

		Vec3 sumEL{}, sumER{};
		std::uint32_t cntEL = 0, cntER = 0;
		float maxEZ = fp.crownZ, maxEX = fp.cheekHalfW;
		for (const auto& p : headV) {
			const float ax = std::fabs(p.x);
			if (p.y >= eyeY + 0.8f || p.y <= fp.backY - 3.5f) {
				continue;
			}
			const float nx = p.x / rx;
			const float ny = (p.y - cy) / ry;
			const float nz = (p.z - cz) / rz;
			const float d2 = nx * nx + ny * ny + nz * nz;
			const bool isEar =
				((p.z > eyeZ + 1.2f) && (ax > 2.8f) && (d2 > 1.08f)) ||
				((p.z > fp.crownZ + 0.55f) && (ax > 1.0f));
			if (!isEar) {
				continue;
			}
			if (p.x < 0.0f) {
				sumEL.x += p.x; sumEL.y += p.y; sumEL.z += p.z; ++cntEL;
			} else {
				sumER.x += p.x; sumER.y += p.y; sumER.z += p.z; ++cntER;
			}
			if (p.z > maxEZ) maxEZ = p.z;
			if (ax > maxEX) maxEX = ax;
		}

		if (cntEL >= 25 && cntER >= 25) {
			fp.hasProtrudingEars = true;
			fp.earVertCount = cntEL + cntER;
			fp.earLCenter = { sumEL.x / cntEL, sumEL.y / cntEL, sumEL.z / cntEL };
			fp.earRCenter = { sumER.x / cntER, sumER.y / cntER, sumER.z / cntER };
			fp.earMaxZ = maxEZ;
			fp.earMaxX = maxEX;
		}

		return fp;
	}
}
