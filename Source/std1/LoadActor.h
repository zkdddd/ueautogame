// Copyright Epic Games, Inc. All Rights Reserved.

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "LoadActor.generated.h"

class UStaticMeshComponent;

/**
 * 单个负载单元。每帧在 Game 线程执行可控量的数学运算，
 * 用于制造 CPU Game 线程压力。WorkIterations 是主旋钮。
 */
UCLASS()
class ALoadActor : public AActor
{
	GENERATED_BODY()

public:

	ALoadActor();

	virtual void Tick(float DeltaSeconds) override;

	UPROPERTY(VisibleAnywhere, Category="Load")
	TObjectPtr<UStaticMeshComponent> MeshComp;

	/** 是否每帧旋转，额外产生场景变换与渲染同步开销 */
	UPROPERTY(EditAnywhere, Category="Load")
	bool bAnimate = true;

	UPROPERTY(EditAnywhere, Category="Load")
	float RotationSpeed = 90.f;

	/** 每帧数学迭代次数。0 表示只保留 Tick 调度开销 */
	UPROPERTY(EditAnywhere, Category="Load", meta=(ClampMin="0", ClampMax="200000"))
	int32 WorkIterations = 200;

private:

	// 把运算结果存下来，防止编译器把整段循环优化掉
	float Accumulator = 0.f;
};
