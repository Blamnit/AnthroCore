#pragma once

namespace AnthroCore
{
	// Optional soft-dependency integration with F4SE Menu Framework (F4SEMenuFramework.dll).
	// Uses runtime GetModuleHandleW + GetProcAddress so AnthroCore.dll has ZERO hard dependency
	// on F4SE Menu Framework and runs identically whether it is installed or not.
	class MenuFrameworkUI
	{
	public:
		static void TryRegister();
	};
}
