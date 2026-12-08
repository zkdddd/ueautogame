// Copyright Epic Games, Inc. All Rights Reserved.

using UnrealBuildTool;

public class std1 : ModuleRules
{
	public std1(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(new string[] {
			"Core",
			"CoreUObject",
			"Engine",
			"InputCore",
			"EnhancedInput",
			"AIModule",
			"StateTreeModule",
			"GameplayStateTreeModule",
			"UMG",
			"Slate"
		});

		PrivateDependencyModuleNames.AddRange(new string[] { });

		PublicIncludePaths.AddRange(new string[] {
			"std1",
			"std1/Variant_Platforming",
			"std1/Variant_Platforming/Animation",
			"std1/Variant_Combat",
			"std1/Variant_Combat/AI",
			"std1/Variant_Combat/Animation",
			"std1/Variant_Combat/Gameplay",
			"std1/Variant_Combat/Interfaces",
			"std1/Variant_Combat/UI",
			"std1/Variant_SideScrolling",
			"std1/Variant_SideScrolling/AI",
			"std1/Variant_SideScrolling/Gameplay",
			"std1/Variant_SideScrolling/Interfaces",
			"std1/Variant_SideScrolling/UI"
		});

		// Uncomment if you are using Slate UI
		// PrivateDependencyModuleNames.AddRange(new string[] { "Slate", "SlateCore" });

		// Uncomment if you are using online features
		// PrivateDependencyModuleNames.Add("OnlineSubsystem");

		// To include OnlineSubsystemSteam, add it to the plugins section in your uproject file with the Enabled attribute set to true
	}
}
