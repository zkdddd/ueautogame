// Copyright Epic Games, Inc. All Rights Reserved.

#include "PerfAutoPilot.h"

#include "Engine/World.h"
#include "GameFramework/Controller.h"
#include "GameFramework/Pawn.h"
#include "Kismet/GameplayStatics.h"

namespace
{
	/** 一圈多久。24 秒 ≈ 15°/s，正常走路速度下是个半径几米的圆圈 */
	constexpr float TurnPeriodSeconds = 24.f;
}

static TAutoConsoleVariable<int32> CVarPerfAutoPilot(
	TEXT("t.PerfAutoPilot"),
	1,
	TEXT("1 = 自动巡航（性能跑测用），0 = 关闭"),
	ECVF_Cheat);

bool UPerfAutoPilotSubsystem::ShouldCreateSubsystem(UObject* Outer) const
{
	const UWorld* World = Cast<UWorld>(Outer);
	return World != nullptr && World->IsGameWorld();
}

void UPerfAutoPilotSubsystem::OnWorldBeginPlay(UWorld& InWorld)
{
	Super::OnWorldBeginPlay(InWorld);

	Elapsed = 0.f;
	StartYaw = 0.f;
	bLatched = false;
}

void UPerfAutoPilotSubsystem::Tick(float DeltaTime)
{
	if (CVarPerfAutoPilot.GetValueOnGameThread() == 0)
	{
		return;
	}

	UWorld* World = GetWorld();
	APawn* Pawn = World ? UGameplayStatics::GetPlayerPawn(World, 0) : nullptr;
	if (!Pawn)
	{
		// 关卡刚开始时 Pawn 可能还没生成，下一帧再试
		return;
	}

	if (!bLatched)
	{
		StartYaw = Pawn->GetActorRotation().Yaw;
		bLatched = true;
	}

	Elapsed += DeltaTime;
	const float TargetYaw = StartYaw + 360.f * Elapsed / TurnPeriodSeconds;

	// 镜头跟着控制朝向转，否则第三人称相机会一直盯着同一个方向
	if (AController* Controller = Pawn->GetController())
	{
		FRotator Rotation = Controller->GetControlRotation();
		Rotation.Yaw = TargetYaw;
		Rotation.Pitch = 0.f;
		Rotation.Roll = 0.f;
		Controller->SetControlRotation(Rotation);
	}

	// 方向用「目标朝向」而不是「当前朝向」，少一帧延迟；世界空间传入，
	// 这样角色自身的旋转方式（bOrientRotationToMovement 等）不影响结果
	const FVector Direction = FRotator(0.f, TargetYaw, 0.f).Vector();
	Pawn->AddMovementInput(Direction, 1.f);
}

TStatId UPerfAutoPilotSubsystem::GetStatId() const
{
	RETURN_QUICK_DECLARE_CYCLE_STAT(UPerfAutoPilotSubsystem, STATGROUP_Tickables);
}
