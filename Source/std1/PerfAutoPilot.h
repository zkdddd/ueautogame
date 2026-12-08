// Copyright Epic Games, Inc. All Rights Reserved.

#pragma once

#include "CoreMinimal.h"
#include "Subsystems/WorldSubsystem.h"
#include "PerfAutoPilot.generated.h"

/**
 * 性能跑测用的自动巡航。
 *
 * 没有输入设备时，让角色沿固定圆周行走并转向，使采集窗口覆盖「移动中的负载」，
 * 而不是站着不动的静态画面。
 *
 * 轨迹只由运行时间决定（目标朝向 = 起始朝向 + 角速度 × t），与帧率无关，
 * 所以同一场景不同轮次的路线一致，数据才可比。
 *
 * 关闭方式：控制台 `t.PerfAutoPilot 0`。
 */
UCLASS()
class STD1_API UPerfAutoPilotSubsystem : public UTickableWorldSubsystem
{
	GENERATED_BODY()

public:
	virtual bool ShouldCreateSubsystem(UObject* Outer) const override;
	virtual void OnWorldBeginPlay(UWorld& InWorld) override;
	virtual void Tick(float DeltaTime) override;
	virtual TStatId GetStatId() const override;

private:
	/** 从关卡开始累计的时间，决定当前朝向 */
	float Elapsed = 0.f;

	/** 出生时的朝向，作为圆周起点 */
	float StartYaw = 0.f;

	/** Pawn 就绪后只取一次起始朝向 */
	bool bLatched = false;
};
