program v_remap_312_original_matrix
  ! #312 diagnostic: run the unchanged FLEXPART 11.2 height and wind remapping
  ! routines on original and on substituted candidate operands. Only the four
  ! observed columns are substituted; U/V remapping is column-local.
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, loutrestart, lcw
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, nzmax, ps, tt2, td2, qvh, tth, etauvheight, etawheight, height, uu, vv
  use verttransform_mod, only: verttransform_ecmwf, verttransform_ecmwf_heights, verttransform_ecmwf_windfields
  implicit none
  integer, parameter :: slot=1, levels=138, columns=4
  character(len=10), parameter :: members(3)=['1994102321','1994102400','1994102403']
  character(len=3), parameter :: height_variants(4)=['OO ','OQ ','TO ','TQS']
  character(len=2), parameter :: remap_variants(4)=['OO','CO','OC','CC']
  integer, parameter :: xs(columns)=[24,24,25,25], ys(columns)=[20,21,20,21]
  character(len=1024) :: input_dir, operand_dir, output_dir
  integer :: member, stream, operands, column, x, y, variant
  real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pv(:,:,:), pressure(:,:,:), rho(:,:,:), derivative(:,:,:)
  real, allocatable :: center(:,:,:), interface_height(:,:,:), t_work(:,:,:), q_work(:,:,:)
  real, allocatable :: tt2_work(:,:), td2_work(:,:), ps_work(:,:), native_height(:,:,:), scratch(:,:,:)
  real :: target_c(levels), target_o(levels), height_c(levels,columns), t_c(levels,columns), q_c(levels,columns)
  real :: surface_c(3,columns)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, operand_dir)
  call get_command_argument(3, output_dir)
  if (len_trim(input_dir)==0 .or. len_trim(operand_dir)==0 .or. len_trim(output_dir)==0 .or. numpf/=1) &
    error stop 'invalid oracle arguments'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(size(members)))
  do member=1,size(members)
    wfname(member)=members(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=65 .or. ny/=41 .or. nxmax/=65 .or. nymax/=41 .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), &
    w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax), &
    pressure(0:nxmax-1,0:nymax-1,nuvzmax), rho(0:nxmax-1,0:nymax-1,nuvzmax), &
    derivative(0:nxmax-1,0:nymax-1,nzmax), center(0:nxmax-1,0:nymax-1,nuvzmax), &
    interface_height(0:nxmax-1,0:nymax-1,nuvzmax), t_work(0:nxmax-1,0:nymax-1,nuvzmax), &
    q_work(0:nxmax-1,0:nymax-1,nuvzmax), native_height(0:nxmax-1,0:nymax-1,nuvzmax), &
    scratch(0:nxmax-1,0:nymax-1,nuvzmax), tt2_work(0:nxmax-1,0:nymax-1), &
    td2_work(0:nxmax-1,0:nymax-1), ps_work(0:nxmax-1,0:nymax-1))
  pv=0.

  do member=1,size(members)
    open(newunit=operands,file=trim(operand_dir)//'/'//members(member)//'.operands.f32', &
      status='old',access='stream',form='unformatted',action='read')
    read(operands) target_c
    do column=1,columns
      read(operands) height_c(:,column),t_c(:,column),q_c(:,column),surface_c(:,column)
    enddo
    close(operands)

    print '(a)', 'VARIANT312 '//members(member)//' baseline'
    call readwind_ecmwf(member,slot,u,v,w)
    call verttransform_ecmwf(slot,u,v,w,pv)
    target_o=height(1:levels)
    native_height=etauvheight(0:nxmax-1,0:nymax-1,1:nuvzmax,slot)

    open(newunit=stream,file=trim(output_dir)//'/'//members(member)//'.original-matrix.f32', &
      status='new',access='stream',form='unformatted',action='write')
    write(stream) target_o
    do column=1,columns
      x=xs(column); y=ys(column)
      write(stream) native_height(x,y,1:levels),tth(x,y,1:levels,slot),qvh(x,y,1:levels,slot), &
        ps(x,y,1,slot),tt2(x,y,1,slot),td2(x,y,1,slot),u(x,y,1:levels),v(x,y,1:levels), &
        uu(x,y,1:levels,slot),vv(x,y,1:levels,slot)
    enddo

    ! Genuine height integration: original, candidate q, candidate T, all candidate inputs.
    do variant=1,size(height_variants)
      t_work=tth(0:nxmax-1,0:nymax-1,1:nuvzmax,slot)
      q_work=qvh(0:nxmax-1,0:nymax-1,1:nuvzmax,slot)
      ps_work=ps(0:nxmax-1,0:nymax-1,1,slot)
      tt2_work=tt2(0:nxmax-1,0:nymax-1,1,slot)
      td2_work=td2(0:nxmax-1,0:nymax-1,1,slot)
      do column=1,columns
        x=xs(column); y=ys(column)
        if (variant==3 .or. variant==4) t_work(x,y,1:levels)=t_c(:,column)
        if (variant==2 .or. variant==4) q_work(x,y,1:levels)=q_c(:,column)
        if (variant==4) then
          ps_work(x,y)=surface_c(1,column)
          tt2_work(x,y)=surface_c(2,column)
          td2_work(x,y)=surface_c(3,column)
        endif
      enddo
      print '(a)', 'VARIANT312 '//members(member)//' height-'//trim(height_variants(variant))
      call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2_work,td2_work,ps_work,q_work,t_work, &
        scratch,rho,derivative,center,interface_height)
      if (variant==1) pressure=scratch
      do column=1,columns
        write(stream) center(xs(column),ys(column),1:levels)
      enddo
    enddo
    call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2(:,:,1,slot),td2(:,:,1,slot), &
      ps(:,:,1,slot),qvh(:,:,:,slot),tth(:,:,:,slot),pressure,rho,derivative,center,interface_height)

    ! Genuine U/V remap: first letter = shared target, second = local native heights.
    do variant=1,size(remap_variants)
      height(1:levels)=target_o
      if (remap_variants(variant)(1:1)=='C') height(1:levels)=target_c
      etauvheight(0:nxmax-1,0:nymax-1,1:nuvzmax,slot)=native_height
      if (remap_variants(variant)(2:2)=='C') then
        do column=1,columns
          etauvheight(xs(column),ys(column),1:levels,slot)=height_c(:,column)
        enddo
      endif
      print '(a)', 'VARIANT312 '//members(member)//' remap-'//remap_variants(variant)
      call verttransform_ecmwf_windfields(slot,nxmax-1,nymax-1,u,v,w,pv,rho,pressure,derivative)
      do column=1,columns
        write(stream) uu(xs(column),ys(column),1:levels,slot),vv(xs(column),ys(column),1:levels,slot)
      enddo
    enddo
    height(1:levels)=target_o
    etauvheight(0:nxmax-1,0:nymax-1,1:nuvzmax,slot)=native_height
    close(stream)
  enddo
end program
