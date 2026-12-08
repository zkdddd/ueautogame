// Copyright Epic Games, Inc. All Rights Reserved.

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "LoadSpawner.generated.h"

class UStaticMesh;

/**
 * 运行时批量生成静态网格体 Actor，用作性能测试的可控负载源。
 * InstanceCount 就是负载旋钮：改数字即改压力，用于验证性能门禁。
 */
UCLASS()
class ALoadSpawner : public AActor
{
	GENERATED_BODY()

public:

	ALoadSpawner();

protected:

	virtual void BeginPlay() override;

	/** 生成的实例数量（性能负载旋钮） */
	UPROPERTY(EditAnywhere, Category="Load", meta=(ClampMin="0", ClampMax="5000"))
	int32 InstanceCount = 200;

	/** 使用的静态网格体，留空则默认使用引擎 Cube */
	UPROPERTY(EditAnywhere, Category="Load")
	TObjectPtr<UStaticMesh> Mesh;

	/** 网格体之间的间距（单位：厘米） */
	UPROPERTY(EditAnywhere, Category="Load", meta=(ClampMin="50.0"))
	float Spacing = 250.f;

	/** 每行摆放的列数，用来控制方块铺开的形状 */
	UPROPERTY(EditAnywhere, Category="Load", meta=(ClampMin="1"))
	int32 Columns = 20;

	/** 每个实例的缩放 */
	UPROPERTY(EditAnywhere, Category="Load")
	FVector SpawnScale = FVector(2.f, 2.f, 2.f);

	/** 每个实例每帧的数学迭代次数，Game 线程压力主旋钮 */
	UPROPERTY(EditAnywhere, Category="Load", meta=(ClampMin="0", ClampMax="200000"))
	int32 WorkIterations = 200;

	/** 是否让实例每帧旋转 */
	UPROPERTY(EditAnywhere, Category="Load")
	bool bAnimate = true;

	UPROPERTY(EditAnywhere, Category="Load")
	float RotationSpeed = 90.f;

	/** 是否保留碰撞。性能测试通常关闭，避免角色被卡住并减少物理开销 */
	UPROPERTY(EditAnywhere, Category="Load")
	bool bEnableCollision = false;
};
